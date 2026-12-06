import {
  applyFadeRecommendations,
  deleteChapter,
  deleteComment,
  deleteSocialClip,
  rejectEdits,
  updateSocialClipDetails,
} from "../api";
import { playPendingPreview } from "../audio/pendingPreview";
import { getClipboard } from "../edit/clipboard";
import {
  type EditFacts,
  type EditKind,
  type EditRole,
  editFacts,
} from "../edit/editSelection";
import { exportRequestNow, exportScopeOf } from "../edit/exportRange";
import { JOIN_MODES, joinTypeChoices } from "../edit/joinType";
import {
  lastClipEndSec,
  replaceableSpan,
  replaceTargetOf,
  scriptOf,
} from "../edit/pickupTarget";
import {
  makeRangeTarget,
  rangeIsCurrent,
  resolveSelectionRange,
} from "../edit/rangeSelection";
import { type Seam, seamById } from "../edit/seam";
import { segmentSelectionOf } from "../edit/segmentSelection";
import {
  canApplyPass12,
  canManageProjects,
  canReviewPendingEdit,
  commentRole,
  hasShareCapability,
  rangeEditMode,
} from "../shareMode";
import { useDawStore } from "../state/dawStore";
import {
  inspectorOpenFor,
  selectedClipIdsOf,
  selectedTrackIdsOf,
} from "../state/selection";
import type { PendingRecordTarget } from "../state/stageSlice";
import type { BarItem, SPLIT_OPTIONS_ARG } from "../system/actionBarSlots";
import { type BarId, resolveBar } from "../system/editActionSets";
import type { HistoryEntryId, ProjectView, Selection } from "../types/project";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  ApiError,
  errorMessage,
  REFINE_GATE_GUI_MESSAGE,
  TRANSCRIPT_REFINE_REQUIRED_CODE,
} from "../utils/apiError";
import { commitCommentActor } from "../utils/commentAuthor";
import { joinModeOf } from "../utils/editMarkerRegistry";
import {
  capturePendingReview,
  finishPendingReview,
} from "../utils/pendingReviewPass";
import { oneWordOf, wordSelection } from "../utils/rangeSelect";
import {
  siblingSplitLanes,
  speakerLaneMoveTarget,
} from "../utils/speakerSplit";
import { toastCopy } from "../utils/toastCatalog";
import {
  bounceRunning,
  cancelBounce,
  exportBusyReason,
  startBounce,
} from "./bounceRunnerHandle";
import { COMMANDS } from "./catalog";
import { bleedKeepReason, selectedBleedRegion } from "./clipBleed";
import { buildCommandContext, evaluateWhen } from "./context";
import { runDeleteClips } from "./editing";
import { inProject, removeEnvelopePoint } from "./envelopes";
import { registerCommand } from "./execute";
import { fixTextAvailability } from "./fixTextAvailability";
import { acceptPending } from "./pendingAccept";
import {
  decideThroughSheet,
  EXACT_RANGE_REVIEW_REASON,
  focusPendingTimingField,
  pendingBarWords,
  pendingDecisionBusy,
} from "./pendingDecision";
import { playSpan } from "./playSpan";
import { executePointerCommand } from "./pointer";
import { REMOVE_ONE_TRACK } from "./projectMedia";
import {
  armRangeDraft,
  PLAY_FULL_MIX_LABEL,
  rangeActionDescriptors,
  runRangeAction,
} from "./rangeActions";
import { announceRefusal } from "./refusal";
import {
  appliedMuteKeepReason,
  EDITING_OFF_REASON,
  hearAcross,
  hearAppliedMute,
  keepSelectedAppliedMute,
  replayIfInspected,
  restoreSeam,
  seamKeepReason,
  setSeamJoin,
} from "./seamCommands";
import { seekTransport } from "./seek";
import { ignoreWouldRestore } from "./transcriptIgnore";
import { requestInlineEdit } from "./transcriptWord";
import type { ExecuteResult } from "./types";
import { wordUnderPlayhead } from "./wordUnderPlayhead";

type VerbArg = string | undefined;

const disabled = (reason: string): ExecuteResult => ({
  status: "disabled",
  reason,
});
const SELECT_TO_HEAR_APPLIED = "Select a suggestion to hear it applied.";
const OK: ExecuteResult = { status: "ok" };

type DawState = ReturnType<typeof useDawStore.getState>;

function editRoleOf(
  s: Pick<DawState, "projectPath" | "shareCapabilities" | "frozenReview">,
): EditRole {
  if (canManageProjects(s.projectPath)) return "host";
  return rangeEditMode(s.projectPath, s.shareCapabilities, s.frozenReview) ===
    "none"
    ? "readOnly"
    : "editor";
}

export function editFactsOf(
  s: Pick<
    DawState,
    | "selection"
    | "project"
    | "projectPath"
    | "shareCapabilities"
    | "frozenReview"
  >,
): EditFacts | null {
  if (!s.project) return null;
  return editFacts(s.selection, s.project, {
    role: editRoleOf(s),
    clipboardHasAudio: getClipboard() != null,
  });
}

export function currentEditFacts(
  s: DawState = useDawStore.getState(),
): EditFacts | null {
  return editFactsOf(s);
}

const HEAR_PAD_SEC = 1;
const MARKER_HEAR_SEC = 3;
const TRACK_HEAR_SEC = 6;

function currentSeam(): Seam | null {
  const { project, selection } = useDawStore.getState();
  return project && selection?.kind === "seam"
    ? seamById(project, selection.id)
    : null;
}

async function setJoinType(arg: VerbArg): Promise<ExecuteResult> {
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

function joinTypeItem(s: DawState): BarItem | null {
  const { project, selection } = s;
  if (
    !project ||
    selection?.kind !== "seam" ||
    !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
  )
    return null;
  const seam = seamById(project, selection.id);
  if (!seam?.abuts) return null;
  const mode = joinModeOf(seam.right);
  return {
    id: "joinType",
    ...(s.joinMutationInFlight ? { disabledReason: BUSY_REASON } : {}),
    options: joinTypeChoices(seam).map((option) => ({
      ...option,
      pressed: option.value === mode,
    })),
  };
}

async function hearVerb(facts: EditFacts): Promise<ExecuteResult> {
  switch (facts.kind) {
    case "words":
    case "range":
      return executePointerCommand("range.play");
    case "clip":
      return facts.span
        ? playSpan(facts.span.start, facts.span.end, 0)
        : disabled("Select a clip to hear it");
    case "seam": {
      const seam = currentSeam();
      return seam ? hearAcross(seam) : disabled("This seam is gone");
    }
    case "appliedMute":
      return hearAppliedMute(facts.span, HEAR_PAD_SEC);
    case "chapter":
    case "social":
    case "comment":
      return facts.span
        ? playSpan(facts.span.start, facts.span.start + MARKER_HEAR_SEC, 0)
        : disabled("Nothing to hear here");
    case "suggestion":
      return hearSide(facts, null);
    case "track": {
      const s = useDawStore.getState();
      const span = trackHearSpan(
        s.project,
        selectedTrackIdsOf(s.selection),
        s.playheadSec,
      );
      return span
        ? playSpan(span.start, span.end, 0)
        : disabled("This track has no audio to hear");
    }
    case "envelopePoint": {
      const s = useDawStore.getState();
      const at = envelopePointTime(s.project, s.selection);
      return at === null
        ? disabled("Nothing to hear here")
        : playSpan(Math.max(0, at - HEAR_PAD_SEC), at + HEAR_PAD_SEC, 0);
    }
    default:
      return disabled("Nothing to hear here");
  }
}

function trackHearSpan(
  project: ProjectView | null,
  trackIds: readonly string[],
  playheadSec: number,
): { start: number; end: number } | null {
  const clips = trackIds.flatMap((id) => project?.clips.tracks[id] ?? []);
  if (clips.length === 0) return null;
  const first = Math.min(...clips.map((clip) => clip.timeline_start));
  const last = Math.max(...clips.map((clip) => clip.timeline_end));
  const start =
    playheadSec >= first && playheadSec < last ? playheadSec : first;
  return { start, end: Math.min(last, start + TRACK_HEAR_SEC) };
}

function envelopePointTime(
  project: ProjectView | null,
  selection: Selection,
): number | null {
  if (selection?.kind !== "envelopePoint") return null;
  const { trackId, pointId } = selection;
  const point = project?.envelopes
    .find((e) => e.track_id === trackId)
    ?.points.find((p) => p.id === pointId);
  return point ? point.time : null;
}

/**
 * Plays the server-rendered preview of the selected suggestion. `null` is plain Hear (the only
 * hear a read-only guest's bar has): the suggested side, or the current side where the server
 * cannot render a suggested one.
 */
async function hearSide(
  facts: EditFacts,
  side: "current" | "suggested" | null,
): Promise<ExecuteResult> {
  if (facts.kind === "bleed") return hearBleed(side === "current");
  const s = useDawStore.getState();
  if (facts.kind !== "suggestion" || s.selection?.kind !== "pending")
    return side === "suggested"
      ? { status: "disabled", reason: SELECT_TO_HEAR_APPLIED, hint: true }
      : disabled("Select a suggestion to hear it");
  const id = s.selection.id;
  const mode =
    side ??
    (s.project?.pending_edits.find((e) => e.id === id)?.suggest_reason
      ? "current"
      : "suggested");
  const outcome = await playPendingPreview(s.projectPath, id, mode);
  if (outcome.status === "ok" || outcome.status === "superseded") return OK;
  return disabled(outcome.reason);
}

/**
 * Before is the source audio as recorded, after is the full mix with the reduction applied.
 */
async function hearBleed(before: boolean): Promise<ExecuteResult> {
  const region = selectedBleedRegion();
  if (!region) return disabled("Select one automatic region below");
  const mode = await executePointerCommand("transport.audition", {
    mode: before ? "raw" : "mix",
  });
  if (mode.status !== "ok") return mode;
  const { start, end } = region.timelineSpan;
  return playSpan(start, end, HEAR_PAD_SEC);
}

/** Moves the playhead to the start of the selected suggestion. */
async function seekPending(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (facts.kind !== "suggestion" || s.selection?.kind !== "pending")
    return disabled("Select a suggestion to seek to it");
  const id = s.selection.id;
  const edit = s.project?.pending_edits.find((e) => e.id === id);
  const at = edit ? (edit.timeline_start ?? edit.source_start) : null;
  if (at == null)
    return disabled("This suggestion has no place on the timeline");
  return seekTransport(at);
}

async function decidePending(
  action: "approve" | "reject",
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (selection?.kind !== "pending" || !s.project)
    return disabled("Select a suggestion first");
  const edit = s.project.pending_edits.find((e) => e.id === selection.id);
  if (!edit || edit.applied) return disabled("That suggestion is gone");
  if (!canReviewPendingEdit(s.projectPath, s.shareCapabilities))
    return disabled(
      edit.exact_range
        ? EXACT_RANGE_REVIEW_REASON
        : "This link cannot decide suggestions",
    );
  if (pendingDecisionBusy(s, edit.id)) return disabled(BUSY_REASON);
  const { projectPath, projectEpoch } = s;
  const sameProject = () => {
    const live = useDawStore.getState();
    return (
      live.projectPath === projectPath && live.projectEpoch === projectEpoch
    );
  };
  s.setPendingDecisionInFlight(edit.id);
  s.setPendingRefineGate(null);
  try {
    const sheet = await decideThroughSheet(edit.id, action);
    if (sheet) return sheet;
    if (action === "approve") {
      await acceptPending(projectPath, edit);
      return OK;
    }
    const capture = capturePendingReview(action, projectPath, edit);
    const outcome = await rejectEdits(projectPath, [edit.id]);
    if (sameProject()) finishPendingReview(capture, outcome);
    return OK;
  } catch (error) {
    const reason = errorMessage(error);
    if (sameProject()) {
      const gated =
        error instanceof ApiError &&
        error.code === TRANSCRIPT_REFINE_REQUIRED_CODE;
      const live = useDawStore.getState();
      // The sheet's recovery form reads this: the refusal came from the bar, not the sheet.
      const stillSelected =
        live.selection?.kind === "pending" && live.selection.id === edit.id;
      if (gated && stillSelected) live.setPendingRefineGate(edit.id);
      live.announceStatus(gated ? REFINE_GATE_GUI_MESSAGE : reason, {
        tone: "error",
        ...(gated
          ? {
              action: {
                label: "Open Inspect",
                run: () => {
                  const now = useDawStore.getState();
                  if (
                    now.selection?.kind === "pending" &&
                    now.selection.id === edit.id
                  )
                    now.setInspectorOpen(true);
                },
              },
            }
          : {}),
      });
    }
    return { status: "disabled", reason, told: true };
  } finally {
    const live = useDawStore.getState();
    if (live.pendingDecisionInFlight === edit.id)
      live.setPendingDecisionInFlight(null);
  }
}

function selectedPendingId(s: Pick<DawState, "selection">): string | null {
  return s.selection?.kind === "pending" ? s.selection.id : null;
}

/**
 * Level on a track's More menu: open the track's details and put focus on its
 * Level field, so a touch user reaches the level the compact header leaves out.
 * The field is a scrub (drag it, or use the arrow keys); focusing it opens no
 * keyboard.
 */
async function openTrackLevel(): Promise<ExecuteResult> {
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

const LEVEL_FOCUS_BUDGET_MS = 2000;

async function inspectPending(open = false): Promise<ExecuteResult> {
  const result = await executePointerCommand(
    "edit.inspect",
    open ? { open } : {},
  );
  const s = useDawStore.getState();
  if (
    s.selection?.kind === "pending" &&
    inspectorOpenFor(s.selection, s.inspectorKey)
  )
    focusPendingTimingField(s.selection.id);
  return result;
}

async function keep(facts: EditFacts): Promise<ExecuteResult> {
  if (facts.kind === "suggestion") return decidePending("reject");
  if (facts.kind === "bleed")
    return executePointerCommand("edit.restoreClipBleed");
  if (facts.kind === "seam") {
    const seam = currentSeam();
    if (seam?.kind !== "cut") return disabled("Nothing was cut here");
    return restoreSeam(seam);
  }
  if (facts.kind === "appliedMute") return keepSelectedAppliedMute();
  if (facts.kind === "words") {
    if (!facts.holdsCut) return disabled("Nothing was cut here");
    // The server restores a mute but not a removal; a removal comes back with
    // History's Undo, which is the honest way to say Keep.
    const opened = await executePointerCommand("edit.history");
    if (opened.status === "ok")
      useDawStore.getState().announceStatus(toastCopy("edit.keepCutHistory"));
    return opened;
  }
  return disabled("Nothing to keep here");
}

async function runCutSelection(
  args: Record<string, unknown> = {},
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const selection = s.selection;
  if (typeof args.clipId === "string" && args.clipId)
    return runDeleteClips([args.clipId], false);
  switch (selection?.kind) {
    case "clip":
      return runDeleteClips([...selectedClipIdsOf(selection)], false);
    case "range":
    case "transcriptRange":
      return runRangeAction("cut");
    case "pending":
      return decidePending("approve");
    case "chapter":
    case "envelopePoint":
      return removeMarker(selection);
    default:
      if (!selection && s.isPlaying && s.stage === "edit")
        return selectWordUnderPlayhead();
      return disabled(
        selection
          ? "There is nothing to cut in this selection"
          : "No clip selected",
      );
  }
}

function selectWordUnderPlayhead(): ExecuteResult {
  const s = useDawStore.getState();
  const word = s.project
    ? wordUnderPlayhead(
        s.project,
        s.playheadSec,
        s.rangeDraft?.trackIds ?? null,
        s,
      )
    : null;
  if (!word) return disabled("No word under the playhead");
  s.stopFollow("local");
  s.setIsPlaying(false);
  s.setSelection(wordSelection(word));
  s.announceStatus(toastCopy("edit.selectedWord", word.text));
  return OK;
}

/** Host only, like the social clip's own Inspector. */
async function approveSocial(): Promise<ExecuteResult> {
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

async function removeRecord(
  id: string,
  noun: string,
  hostReason: string,
  remove: (path: string, id: string) => Promise<HistoryEntryId | null>,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath)) return disabled(hostReason);
  try {
    const undo = await remove(s.projectPath, id);
    const store = useDawStore.getState();
    store.setSelection(null);
    store.announceStatus(toastCopy("edit.recordRemoved", noun), {
      undo,
      kind: "delete",
    });
    return OK;
  } catch (error) {
    return disabled(errorMessage(error));
  }
}

const removeSocial = (id: string) =>
  removeRecord(
    id,
    "Social clip",
    "Only the host can remove a social clip",
    deleteSocialClip,
  );

const removeComment = (id: string) =>
  removeRecord(
    id,
    "Comment",
    "Only the host can remove a comment",
    deleteComment,
  );

async function resolveComment(): Promise<ExecuteResult> {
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

const SMOOTH_ONE_TRACK = "Select one track to smooth its joins";
const LEVEL_ONE_TRACK = "Select one track to set its level";

async function smoothJoins(): Promise<ExecuteResult> {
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

async function removeMarker(
  selection: Extract<Selection, { kind: "chapter" | "envelopePoint" }>,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  try {
    if (selection.kind === "chapter") {
      if (!canManageProjects(s.projectPath))
        return disabled("Only the host can remove a chapter");
      await deleteChapter(s.projectPath, selection.time, selection.id);
      const store = useDawStore.getState();
      store.setSelection(null);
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

export function splitPlan(
  facts: EditFacts,
  selection: Selection,
  project: ProjectView,
  playheadSec: number,
): { atTime: number; extraAtTimes: number[]; trackIds?: string[] } | string {
  if (facts.kind === "words" || facts.kind === "range") {
    if (!facts.span) return "This selection has no place on the timeline";
    const trackIds = [...facts.span.trackIds];
    const edges = [facts.span.start, facts.span.end];
    return {
      atTime: edges[0]!,
      extraAtTimes: edges[1]! > edges[0]! ? [edges[1]!] : [],
      ...(trackIds.length ? { trackIds } : {}),
    };
  }
  if (facts.kind === "clip") {
    const ids = new Set(selectedClipIdsOf(selection));
    const clips = Object.values(project.clips.tracks)
      .flat()
      .filter((clip) => ids.has(clip.id));
    const inside = clips.filter(
      (clip) =>
        playheadSec > clip.timeline_start && playheadSec < clip.timeline_end,
    );
    if (!inside.length) return "Move the playhead onto the clip to split it";
    return {
      atTime: playheadSec,
      extraAtTimes: [],
      trackIds: [...new Set(inside.map((clip) => clip.track_id))],
    };
  }
  return { atTime: playheadSec, extraAtTimes: [] };
}

async function split(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!s.project) return disabled("No project loaded");
  const plan = splitPlan(facts, s.selection, s.project, s.playheadSec);
  if (typeof plan === "string") return disabled(plan);
  const atRangeEdges = facts.kind === "words" || facts.kind === "range";
  return executePointerCommand(
    "edit.bladeCut",
    atRangeEdges ? { ...plan, atRangeEdges } : plan,
  );
}

async function comment(facts: EditFacts): Promise<ExecuteResult> {
  if (facts.kind === "words" || facts.kind === "range")
    return executePointerCommand("range.comment");
  if (facts.kind === "seam" && facts.span)
    return executePointerCommand("comment.draftAt", {
      atTime: facts.span.start,
      trackId: facts.span.trackIds[0],
    });
  return executePointerCommand("comment.draftAt", {});
}

/** Open Record, then park the target for its room; a refusal parks nothing. */
async function openRecordWith(
  target: PendingRecordTarget,
): Promise<ExecuteResult> {
  const opened = await executePointerCommand("stage.record");
  if (opened.status !== "ok") return opened;
  useDawStore.getState().setPendingRecordTarget(target);
  return opened;
}

/**
 * The Record verb from Edit. Over words or a range it is Re-record: a pickup
 * that replaces the selection. On the playhead it is Record here: an insert.
 */
async function record(facts: EditFacts): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath))
    return disabled("Only the host can record");
  if (facts.kind === "words" || facts.kind === "range") {
    const span = replaceableSpan(facts.span, s.project);
    if (!span) return disabled("Select words or a range on the timeline first");
    return openRecordWith(
      replaceTargetOf(span, scriptOf(s.selection, s.project)),
    );
  }
  return recordHere();
}

/**
 * Record here: open Record with an Insert target, at `atSec` (the held time of
 * the create menu) or else the playhead. Host only. On an empty timeline there
 * is nothing to insert into, so Record opens with its default target.
 */
export async function recordHere(atSec?: number): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  if (!canManageProjects(s.projectPath))
    return disabled("Only the host can record");
  if (lastClipEndSec(s.project) === undefined)
    return executePointerCommand("stage.record");
  return openRecordWith({ kind: "insert", at_sec: atSec ?? s.playheadSec });
}

function singleClipTarget(project: ProjectView, selection: Selection) {
  const ids = selectedClipIdsOf(selection);
  if (ids.length !== 1) return null;
  const clip = Object.values(project.clips.tracks)
    .flat()
    .find((entry) => entry.id === ids[0]);
  return clip
    ? makeRangeTarget(
        project,
        [{ start: clip.timeline_start, end: clip.timeline_end }],
        [clip.track_id],
      )
    : null;
}

export async function runMute(): Promise<ExecuteResult> {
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

export async function runEditVerb(
  id: BarId,
  facts: EditFacts,
  arg?: VerbArg,
): Promise<ExecuteResult> {
  const s = useDawStore.getState();
  const live = currentEditFacts(s);
  if (!live || live.kind !== facts.kind)
    return announceRefusal(disabled("The selection changed. Try again."));
  return announceRefusal(await dispatch(id, live, arg));
}

async function dispatch(
  id: BarId,
  facts: EditFacts,
  arg: VerbArg,
): Promise<ExecuteResult> {
  switch (id) {
    case "hear":
      return hearVerb(facts);
    case "seek":
      return seekPending(facts);
    case "hearBefore":
      return hearSide(facts, "current");
    case "hearAfter":
      return hearSide(facts, "suggested");
    case "cut":
      return executePointerCommand("edit.delete");
    case "shorten":
    case "lower":
      return decidePending("approve");
    case "keep":
      return keep(facts);
    case "split":
      return split(facts);
    case "addChapter":
      return executePointerCommand("edit.addChapter");
    case "comment":
      return comment(facts);
    case "fixText": {
      // A chapter's text is its Title field, the Inspector's first control.
      if (facts.kind === "chapter")
        return executePointerCommand("edit.inspect", { open: true });
      const word = oneWordOf(useDawStore.getState().selection);
      return word
        ? requestInlineEdit(word.trackId, word.sourceId ?? null, word.wordIndex)
        : disabled("Select one word to fix its text");
    }
    case "record":
      return record(facts);
    case "paste":
      return executePointerCommand("edit.paste");
    case "export":
      return exportVerb(facts, arg);
    case "remove": {
      const selection = useDawStore.getState().selection;
      if (selection?.kind === "social") return removeSocial(selection.id);
      if (selection?.kind === "comment") return removeComment(selection.id);
      if (selection?.kind === "track")
        return executePointerCommand("track.remove");
      return selection?.kind === "chapter" ||
        selection?.kind === "envelopePoint"
        ? removeMarker(selection)
        : disabled("Nothing to remove here");
    }
    case "more":
      return executePointerCommand("edit.more");
    case "inspect":
      return facts.kind === "suggestion"
        ? inspectPending()
        : executePointerCommand("edit.inspect");
    case "copy":
      return executePointerCommand("edit.copy");
    case "saveSegment":
      return executePointerCommand("segment.save");
    case "insertSegment":
      return executePointerCommand("segment.insert");
    case "fillRoomTone":
      return executePointerCommand("range.fillRoomTone");
    case "moveToSpeaker":
      return executePointerCommand("range.moveSpeakerLane", {
        toLaneId: arg,
      });
    case "adjustBounds":
      return facts.kind === "suggestion"
        ? inspectPending(true)
        : executePointerCommand("edit.inspect", { open: true });
    case "fade":
    case "moveToTrack":
      return executePointerCommand("edit.inspect", { open: true });
    case "joinType":
      return setJoinType(arg);
    case "level":
      return facts.count > 1 ? disabled(LEVEL_ONE_TRACK) : openTrackLevel();
    case "moveTrackUp":
      return executePointerCommand("track.moveUp");
    case "moveTrackDown":
      return executePointerCommand("track.moveDown");
    case "smoothJoins":
      return smoothJoins();
    case "approve":
      return facts.kind === "suggestion"
        ? decidePending("approve")
        : approveSocial();
    case "resolve":
      return resolveComment();
    default:
      // A mute is a More row of its own id.
      if ((id as string) === "mute") return executePointerCommand("edit.mute");
      return disabled("That action is not available here yet");
  }
}

const OPTIONS_ARG: typeof SPLIT_OPTIONS_ARG = "options";

async function exportVerb(
  facts: EditFacts,
  arg: VerbArg,
): Promise<ExecuteResult> {
  if (arg === OPTIONS_ARG) return { status: "ok" };
  if (bounceRunning()) return cancelBounce();
  if (facts.kind === "range") return executePointerCommand("range.bounce");
  const { project, selection, soloTracks } = useDawStore.getState();
  if (!project) return disabled("Open a project");
  const scope = exportScopeOf(project, selection);
  if (!scope.ok) return disabled(scope.reason);
  const made = exportRequestNow(project, scope.scope, soloTracks);
  return made.ok ? startBounce(made.request) : disabled(made.reason);
}

// The bar draws what resolveBar says minus what is not wired yet, so no button is a dead end.
export const WIRED_VERBS: Readonly<Record<EditKind, readonly BarId[]>> = {
  playhead: [
    "split",
    "addChapter",
    "record",
    "paste",
    "export",
    "insertSegment",
  ],
  words: [
    "hear",
    "keep",
    "split",
    "comment",
    "fixText",
    "record",
    "more",
    "inspect",
  ],
  range: ["hear", "split", "comment", "record", "export", "more", "inspect"],
  clip: ["hear", "split", "comment", "cut", "more", "inspect"],
  seam: ["hear", "joinType", "keep", "comment", "inspect"],
  appliedMute: ["hear", "keep", "inspect"],
  suggestion: ["hearBefore", "hearAfter", "keep", "comment", "more", "inspect"],
  chapter: ["hear", "fixText", "remove", "inspect"],
  social: ["hear", "comment", "remove", "inspect"],
  comment: ["remove", "inspect"],
  track: ["hear", "export", "remove", "more", "inspect"],
  envelope: ["inspect"],
  envelopePoint: ["hear", "remove", "inspect"],
  bleed: ["hearBefore", "hearAfter", "keep", "inspect"],
};

const WIRED_MORE: ReadonlySet<string> = new Set([
  "mute",
  "copy",
  "saveSegment",
  "insertSegment",
  "moveToSpeaker",
  "fillRoomTone",
  "adjustBounds",
  "seek",
  "fade",
  "moveToTrack",
  "level",
  "moveTrackUp",
  "moveTrackDown",
  "smoothJoins",
]);

const WIRED_PRIMARY: ReadonlySet<string> = new Set([
  "cut",
  "shorten",
  "lower",
  "approve",
  "resolve",
]);

export function registerEditVerbCommands(): void {
  registerCommand("edit.delete", (args) => runCutSelection(args));
  registerCommand("edit.hear", () => withFacts((facts) => hearVerb(facts)));
  registerCommand("edit.hearBefore", () =>
    withFacts((facts) => hearSide(facts, "current")),
  );
  registerCommand("edit.hearAfter", () =>
    withFacts((facts) => hearSide(facts, "suggested")),
  );
  registerCommand("edit.keep", () => withFacts((facts) => keep(facts)));
  registerCommand("edit.split", () => withFacts((facts) => split(facts)));
  registerCommand("edit.mute", () => runMute());
  registerCommand("record.here", (args) => {
    const at = args.atTime;
    if (at === undefined || at === null) return recordHere();
    if (typeof at !== "number" || !Number.isFinite(at) || at < 0)
      return disabled("atTime must be a time");
    return recordHere(at);
  });
  registerCommand("edit.inspect", (args) => {
    const s = useDawStore.getState();
    if (!s.selection) return armRangeDraft();
    // open: true is a double-click, which never closes it
    s.setInspectorOpen(
      args.open === true || !inspectorOpenFor(s.selection, s.inspectorKey),
    );
    return OK;
  });
  registerCommand("segment.save", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath)) return disabled(SEGMENT_HOST_ONLY);
    const found = segmentSelectionOf(s.project, s.selection);
    if (!found.ok) return disabled(found.reason);
    s.setSaveSegmentOpen(true);
    return OK;
  });
  registerCommand("segment.insert", () => {
    const s = useDawStore.getState();
    if (!canManageProjects(s.projectPath))
      return disabled(SEGMENT_INSERT_HOST_ONLY);
    s.setInsertSegmentOpen(true);
    return OK;
  });
  registerCommand("edit.more", () => {
    const s = useDawStore.getState();
    const facts = currentEditFacts(s);
    if (!facts) return disabled("No project loaded");
    if (barModelOf(facts, s).more.length === 0)
      return disabled("There are no more actions here");
    s.requestMore();
    return OK;
  });
}

async function withFacts(
  run: (facts: EditFacts) => Promise<ExecuteResult> | ExecuteResult,
): Promise<ExecuteResult> {
  const facts = currentEditFacts();
  if (!facts) return disabled("No project loaded");
  return run(facts);
}

type BarModel = {
  readonly leading: "scope" | "count" | null;
  readonly items: readonly BarItem[];
  readonly more: readonly BarItem[];
  readonly primary: (BarItem & { readonly disabledReason?: string }) | null;
};

function trackRemoveReason(facts: EditFacts): string | null {
  const def = COMMANDS["track.remove"];
  if (!def) return null;
  const gate = evaluateWhen(def.when, buildCommandContext());
  if (!gate.ok) return gate.reason;
  return facts.count > 1 ? REMOVE_ONE_TRACK : null;
}

const RESTORE_IGNORED_LABEL = "Restore ignored words";
const SPEAKER_HOST_ONLY =
  "Only the host can move a reply between speaker tracks";
const SEGMENT_HOST_ONLY = "Only the host can save to the segment library";
const SEGMENT_INSERT_HOST_ONLY =
  "Only the host can insert from the segment library";
const STALE_RANGE = "Selected audio changed. Select the range again.";

function wordsRestoreAvailability(
  s: DawState,
): { reason: string | null } | null {
  if (
    s.stage !== "edit" ||
    !canManageProjects(s.projectPath) ||
    s.selection?.kind !== "transcriptRange" ||
    !s.project ||
    !ignoreWouldRestore(s.project, s.selection)
  )
    return null;
  return {
    reason:
      s.project.meta.hydration?.transcript_words === false
        ? "Transcript words not loaded"
        : s.rangeBusy
          ? "Range action in progress"
          : s.joinMutationInFlight
            ? "Wait for the join edit"
            : null,
  };
}

function pendingVerbReason(facts: EditFacts, s: DawState): string | undefined {
  if (!canReviewPendingEdit(s.projectPath, s.shareCapabilities))
    return facts.exactRange
      ? EXACT_RANGE_REVIEW_REASON
      : "This link cannot decide suggestions";
  return pendingDecisionBusy(s, selectedPendingId(s)) ? BUSY_REASON : undefined;
}

export function barModelOf(
  facts: EditFacts,
  s: DawState,
  exporting: boolean = bounceRunning(),
  cancelReason: string | null = null,
): BarModel {
  const resolved = resolveBar(facts);
  const wired = WIRED_VERBS[facts.kind];
  const project = s.project;
  const rangeLike = facts.kind === "words" || facts.kind === "range";
  const resolution =
    project && rangeLike ? resolveSelectionRange(project, s.selection) : null;
  const target =
    resolution?.targets.length === 1 ? resolution.targets[0]! : null;
  const descriptors = resolution
    ? rangeActionDescriptors(s, target, resolution.refreshing)
    : [];
  const descriptor = (action: string) =>
    descriptors.find((d) => d.action === action);
  const readOnly = facts.role === "readOnly";
  const pendingId = selectedPendingId(s);
  const pendingEdit =
    facts.kind === "suggestion"
      ? project?.pending_edits.find((e) => e.id === pendingId)
      : undefined;
  const pendingWords = pendingEdit ? pendingBarWords(pendingEdit) : null;

  const items: BarItem[] = resolved.bar
    .filter((id) => readOnly || wired.includes(id))
    .filter(
      (id) =>
        id !== "fixText" ||
        facts.kind === "chapter" ||
        oneWordOf(s.selection) !== null,
    )
    .filter(
      (id) =>
        id !== "record" || !rangeLike || replaceableSpan(facts.span, project),
    )
    .map(
      (id) => (id === "joinType" ? joinTypeItem(s) : { id }) as BarItem | null,
    )
    .filter((item): item is BarItem => item !== null)
    .map((item): BarItem => {
      const { id } = item;
      const guestMix =
        id === "hear" && descriptor("play")?.label === PLAY_FULL_MIX_LABEL;
      if (guestMix) return { id, label: PLAY_FULL_MIX_LABEL };
      if (
        id === "comment" &&
        s.guestMode &&
        !hasShareCapability(s.shareCapabilities, "comment")
      )
        return { id, disabledReason: "This share cannot add comments" };
      if (id === "keep" && facts.kind === "seam") {
        const reason = seamKeepReason(s);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "keep" && facts.kind === "appliedMute") {
        const reason = appliedMuteKeepReason(s);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "keep" && facts.kind === "suggestion") {
        const reason = pendingVerbReason(facts, s);
        return {
          id,
          label: pendingWords?.reject ?? "Keep",
          ...(reason ? { disabledReason: reason } : {}),
        };
      }
      if (id === "fixText" && facts.kind !== "chapter") {
        const available = fixTextAvailability(s);
        return available.ok ? item : { id, disabledReason: available.reason };
      }
      if (id === "keep" && facts.kind === "bleed") {
        const reason = bleedKeepReason();
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "remove" && facts.kind === "track") {
        const reason = trackRemoveReason(facts);
        return reason ? { id, disabledReason: reason } : item;
      }
      if (id === "record")
        return { id, label: rangeLike ? "Re-record" : "Record here" };
      if (id === "export") {
        if (exporting)
          return {
            id,
            label: "Cancel export",
            pressed: true,
            ...(cancelReason ? { disabledReason: cancelReason } : {}),
          };
        const reason =
          exportBusyReason(s.activityJob) ?? descriptor("bounce")?.reason;
        return reason ? { id, disabledReason: reason } : item;
      }
      return item;
    });

  const more: BarItem[] = [];
  for (const id of resolved.more) {
    if (!WIRED_MORE.has(id)) continue;
    if (id === "mute") {
      if (facts.kind === "clip" && selectedClipIdsOf(s.selection).length !== 1)
        continue;
      const d = descriptor("mute");
      const restore =
        facts.kind === "words" ? wordsRestoreAvailability(s) : null;
      const label = restore
        ? RESTORE_IGNORED_LABEL
        : d && d.label !== "Mute"
          ? d.label
          : null;
      const reason = restore ? restore.reason : d?.reason;
      more.push({
        id,
        ...(label ? { label } : {}),
        ...(reason ? { disabledReason: reason } : {}),
      });
    } else if (id === "moveTrackUp" || id === "moveTrackDown") {
      const up = id === "moveTrackUp";
      const commandId = up ? "track.moveUp" : "track.moveDown";
      const def = COMMANDS[commandId];
      const gate = def
        ? evaluateWhen(def.when, buildCommandContext())
        : { ok: false as const, reason: `Unknown command: ${commandId}` };
      const reason = gate.ok
        ? null
        : gate.reason === "Already at top"
          ? "This track is already first."
          : gate.reason === "Already at bottom"
            ? "This track is already last."
            : gate.reason;
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "level") {
      // A view-only link still opens the details, where the Level field says why it is read-only.
      more.push(
        facts.count > 1 ? { id, disabledReason: LEVEL_ONE_TRACK } : { id },
      );
    } else if (id === "smoothJoins") {
      const reason = !canApplyPass12(
        s.projectPath,
        s.guestMode,
        s.shareCapabilities,
      )
        ? EDITING_OFF_REASON
        : facts.count > 1
          ? SMOOTH_ONE_TRACK
          : null;
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "saveSegment") {
      const found = segmentSelectionOf(project ?? null, s.selection);
      more.push(found.ok ? { id } : { id, disabledReason: found.reason });
    } else if (id === "fillRoomTone") {
      const reason = descriptor("fillRoomTone")?.reason;
      more.push(reason ? { id, disabledReason: reason } : { id });
    } else if (id === "moveToSpeaker") {
      const move = project ? speakerLaneMoveTarget(project, target) : null;
      if (!move || !project) continue;
      const reason =
        target && !rangeIsCurrent(project, target)
          ? STALE_RANGE
          : !canManageProjects(s.projectPath)
            ? SPEAKER_HOST_ONLY
            : s.rangeBusy || s.joinMutationInFlight
              ? BUSY_REASON
              : null;
      for (const lane of siblingSplitLanes(project.tracks, move.fromLaneId)) {
        more.push({
          id,
          arg: lane.id,
          label: `Move to ${lane.label || lane.id}`,
          ...(reason ? { disabledReason: reason } : {}),
        });
      }
    } else {
      more.push({ id });
    }
  }
  const at = items.findIndex((item) => item.id === "more");
  if (!more.length && at >= 0) items.splice(at, 1);

  let primary: BarModel["primary"] = null;
  const id = resolved.primary;
  if (id && WIRED_PRIMARY.has(id)) {
    const cut = rangeLike ? descriptor("cut") : undefined;
    const reason =
      cut?.reason ??
      (facts.kind === "suggestion"
        ? pendingVerbReason(facts, s)
        : facts.kind === "comment" && !canManageProjects(s.projectPath)
          ? "Only the host can resolve a comment"
          : undefined);
    const label =
      id === "approve" && pendingWords?.accept === "Leave"
        ? "Leave"
        : cut && cut.label !== "Cut"
          ? cut.label
          : undefined;
    primary = {
      id,
      ...(label ? { label } : {}),
      ...(reason ? { disabledReason: reason } : {}),
    };
  }
  return { leading: resolved.leading, items, more, primary };
}
