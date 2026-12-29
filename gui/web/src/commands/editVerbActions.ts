import {
  applyFadeRecommendations,
  deleteChapter,
  updateSocialClipDetails,
} from "../api";
import type { EditFacts } from "../edit/editSelection";
import { exportRequestNow, exportScopeOf } from "../edit/exportRange";
import { JOIN_MODES } from "../edit/joinType";
import { canApplyPass12, canManageProjects, commentRole } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { samePick, selectedClipIdsOf } from "../state/selection";
import type { Selection } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { commitCommentActor } from "../utils/commentAuthor";
import { toastCopy } from "../utils/toastCatalog";
import { bounceRunning, cancelBounce, startBounce } from "./bounceRunnerHandle";
import {
  currentSeam,
  disabled,
  OK,
  SMOOTH_ONE_TRACK,
  singleClipTarget,
  type VerbArg,
} from "./editVerbFacts";
import { inProject, removeEnvelopePoint } from "./envelopes";
import { executePointerCommand } from "./pointer";
import { runRangeAction } from "./rangeActions";
import {
  EDITING_OFF_REASON,
  replayIfInspected,
  setSeamJoin,
} from "./seamCommands";
import type { ExecuteResult } from "./types";
import { wordsRestoreAvailability } from "./wordsRestoreAvailability";

const LEVEL_FOCUS_BUDGET_MS = 2000;

export async function setJoinType(arg: VerbArg): Promise<ExecuteResult> {
  const mode = JOIN_MODES.find((candidate) => candidate === arg);
  const seam = currentSeam();
  if (!mode || !seam) return disabled("Select a seam to change its join type");
  const result = await setSeamJoin(seam, mode, null);
  if (result.status === "failed") {
    return { status: "disabled", reason: result.message, told: true };
  }
  if (result.status === "done") replayIfInspected(seam.id);
  return OK;
}

/**
 * Level on a track's More menu: open the track's details and put focus on its
 * Level field, so a touch user reaches the level the compact header leaves out.
 * The field is a scrub (drag it, or use the arrow keys); focusing it opens no
 * keyboard.
 */
export async function openTrackLevel(): Promise<ExecuteResult> {
  const result = await executePointerCommand("edit.inspect", { open: true });
  const { selection, projectEpoch } = useDawStore.getState();
  if (selection?.kind !== "track") return result;
  const trackId = selection.trackId;
  const until = performance.now() + LEVEL_FOCUS_BUDGET_MS;
  const attempt = () =>
    requestAnimationFrame((now) => {
      const state = useDawStore.getState();
      if (
        state.projectEpoch !== projectEpoch ||
        state.selection?.kind !== "track" ||
        state.selection.trackId !== trackId
      )
        return;
      const field = document.querySelector<HTMLElement>(
        '.edit-inspector-slot [data-row="level"] [role="spinbutton"]',
      );
      if (field) {
        field.scrollIntoView?.({ block: "nearest" });
        field.focus({ preventScroll: true });
        if (document.activeElement === field) return;
      }
      if (now < until) attempt();
    });
  attempt();
  return result;
}

/** Host only, like the social clip's own Inspector. */
export async function approveSocial(): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (s.selection?.kind !== "social") return disabled("Select a social clip");
  if (!canManageProjects(s.projectPath))
    return disabled("Only the host can approve a social clip");
  const selectedId = s.selection.id;
  if (s.project?.social_clips.some((c) => c.id === selectedId && c.approved))
    return disabled("Already approved");
  try {
    await updateSocialClipDetails(s.projectPath, s.selection.id, {
      approved: true,
    });
    useDawStore.getState().announceStatus(toastCopy("edit.socialApproved"));
    return OK;
  } catch (error) {
    return disabled(errorMessage(error));
  }
}

export async function resolveComment(): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (s.selection?.kind !== "comment") return disabled("Select a comment");
  const by = commitCommentActor(
    undefined,
    commentRole(s.projectPath, s.guestMode),
  );
  const commentId = s.selection.id;
  const result = await executePointerCommand("comment.resolve", {
    commentId,
    resolved: true,
    by,
  });
  if (result.status === "ok")
    useDawStore.getState().announceStatus(toastCopy("edit.commentResolved"), {
      reverse: {
        run: async () => {
          if (useDawStore.getState().projectPath !== s.projectPath)
            return false;
          const back = await executePointerCommand("comment.resolve", {
            commentId,
            resolved: false,
            by,
          });
          return back.status === "ok";
        },
        done: toastCopy("edit.commentReopened"),
      },
    });
  return result;
}

export async function smoothJoins(): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (selection?.kind !== "track") return disabled(SMOOTH_ONE_TRACK);
  if (selection.trackIds && selection.trackIds.length > 1)
    return disabled(SMOOTH_ONE_TRACK);
  if (!canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities))
    return disabled(EDITING_OFF_REASON);
  try {
    const joins = await applyFadeRecommendations(
      s.projectPath,
      selection.trackId,
    );
    if (joins === 0) s.announceStatus(toastCopy("edit.noJoinsNeedSmoothing"));
    return OK;
  } catch (error) {
    const reason = errorMessage(error);
    useDawStore.getState().announceStatus(reason, { tone: "error" });
    return { status: "disabled", reason, told: true };
  }
}

export async function removeMarker(
  selection: Extract<Selection, { kind: "chapter" | "envelopePoint" }>,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  try {
    if (selection.kind === "chapter") {
      if (!canManageProjects(s.projectPath))
        return disabled("Only the host can remove a chapter");
      await deleteChapter(s.projectPath, selection.time, selection.id);
      if (!inProject(s)) return OK;
      const store = useDawStore.getState();
      if (samePick(store.selection, selection)) store.setSelection(null, null);
      store.announceStatus(toastCopy("edit.recordRemoved", "Chapter"));
      return OK;
    }
    const written = await removeEnvelopePoint(
      selection.trackId,
      selection.pointId,
    );
    if (written.status === "ok") return OK;
    if (inProject(s))
      useDawStore.getState().announceStatus(written.reason, { tone: "error" });
    return { status: "disabled", reason: written.reason, told: true };
  } catch (error) {
    const reason = errorMessage(error);
    useDawStore.getState().announceStatus(reason, { tone: "error" });
    return { status: "disabled", reason, told: true };
  }
}

export async function commentVerb(facts: EditFacts): Promise<ExecuteResult> {
  if (facts.kind === "words" || facts.kind === "range")
    return executePointerCommand("range.comment");
  if (facts.kind === "seam" && facts.span)
    return executePointerCommand("comment.draftAt", {
      atTime: facts.span.start,
      trackId: facts.span.trackIds[0],
    });
  return executePointerCommand("comment.draftAt", {});
}

export async function runMuteVerb(): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (s.stage !== "edit") return executePointerCommand("track.muteToggle");
  switch (s.selection?.kind) {
    case "transcriptRange": {
      const restore = wordsRestoreAvailability(s);
      if (restore?.reason) return disabled(restore.reason);
      return executePointerCommand(
        canManageProjects(s.projectPath)
          ? "transcript.ignoreWords"
          : "range.mute",
      );
    }
    case "range":
      return executePointerCommand("range.mute");
    case "clip": {
      const target = s.project
        ? singleClipTarget(s.project, s.selection)
        : null;
      if (!target)
        return disabled(
          selectedClipIdsOf(s.selection).length > 1
            ? "Select one clip to mute it"
            : "Nothing audible to mute",
        );
      return runRangeAction("mute", target);
    }
    default:
      return executePointerCommand("track.muteToggle");
  }
}

export async function exportVerb(
  facts: EditFacts,
  arg: VerbArg,
  optionsArg: string,
): Promise<ExecuteResult> {
  if (arg === optionsArg) return OK;
  if (bounceRunning()) return cancelBounce();
  if (facts.kind === "range") return executePointerCommand("range.bounce");
  const { project, selection, soloTracks } = useDawStore.getState();
  if (!project) return disabled("Open a project");
  const scope = exportScopeOf(project, selection);
  if (!scope.ok) return disabled(scope.reason);
  const made = exportRequestNow(project, scope.scope, soloTracks);
  return made.ok ? startBounce(made.request) : disabled(made.reason);
}
