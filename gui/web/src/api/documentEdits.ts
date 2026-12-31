import {
  applyDocumentSnapshot,
  redisplayDrafts,
} from "../document/applyDocumentUpdate";
import {
  activateDocumentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import { readNow } from "../document/timesHead";
import {
  type DocumentCommandOptions,
  submitLiveHistoryCommand,
  submitQueuedDocumentCommand,
} from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { holdMixForApproval } from "../state/debleedRuns";
import { HISTORY_PREVIEW_REASON } from "../state/historyPreviewSlice";
import {
  DocumentCommand,
  type DocumentCommandType,
} from "../types/documentCommands.generated";
import {
  type AutomationPoint,
  type ClipRow,
  type FadeCurve,
  type HistoryEntryId,
  type PendingEditView,
} from "../types/project";
import { ApiError } from "../utils/apiError";
import type { EditMode, TrimEdge } from "../utils/clipEdgePreview";
import { DEBLEED_COMMANDS, RUNNING_HELD_CODE } from "../utils/debleedCopy";
import { documentClientId, newCommandId } from "../utils/documentClient";
import { type ClipFadeCurves, clipEdgeCurve } from "../utils/fadeCurves";
import { type ReviewOutcome } from "../utils/pendingReviewPass";
import {
  commandResult,
  type DuckingOutcome,
  type DuckingPlan,
  type DuckingTrackPlan,
  droppedChapterTitlesList,
  duckingPlan,
  isSuggestionRecord,
  landingOutcome,
  type RippleDeleteClipsOutcome,
  type RoomToneBedOutcome,
  replyDroppedChapters,
  replyHistoryHead,
  reviewOutcome,
  type SplitOutcome,
  type SplitPiece,
  splitOutcome,
} from "./documentEditOutcomes";
import { postHostDocumentCommand } from "./documentTransport";
import { followHeldRun } from "./followHeldRun";
import { loadDocumentState } from "./project";

export type {
  DuckingOutcome,
  DuckingPlan,
  DuckingTrackPlan,
  RippleDeleteClipsOutcome,
  RoomToneBedOutcome,
  SplitOutcome,
  SplitPiece,
};
export { replyDroppedChapters, replyHistoryHead };

export async function submitDocumentCommand(
  projectPath: string,
  type: DocumentCommandType,
  payload: Record<string, unknown> = {},
  opts?: DocumentCommandOptions,
): Promise<Record<string, unknown>> {
  if (
    !opts?.replaying &&
    useDawStore.getState().historyPreview != null &&
    useDawStore.getState().projectPath === projectPath
  ) {
    throw new ApiError(HISTORY_PREVIEW_REASON, "history_previewing", 409);
  }
  return submitQueuedDocumentCommand(projectPath, type, payload, opts);
}

export async function approveEdits(
  projectPath: string,
  ids: string[],
  holdBlocked = false,
  refineRecoveryInline = false,
  opts?: { skipUnsure?: true },
): Promise<ReviewOutcome> {
  const pending = useDawStore.getState().project?.pending_edits ?? [];
  const debleeds = pending.some(
    (e) => ids.includes(e.id) && DEBLEED_COMMANDS.has(e.command_type ?? ""),
  );
  const release = debleeds ? holdMixForApproval() : undefined;
  try {
    const result = await submitDocumentCommand(
      projectPath,
      DocumentCommand.ApproveEdits,
      {
        ids,
        ...(holdBlocked ? { hold_blocked: true } : {}),
        ...(opts?.skipUnsure ? { skip_unsure: true } : {}),
      },
      refineRecoveryInline ? { refineRecoveryInline } : undefined,
    );
    const followHeld = async (outcome: ReviewOutcome) => {
      if (outcome.held?.some((h) => h.code === RUNNING_HELD_CODE))
        await followHeldRun(projectPath, ids);
      return outcome;
    };
    const outcome = await followHeld(reviewOutcome(result));
    return outcome.queued && outcome.landing
      ? {
          ...outcome,
          landing: outcome.landing.then((o) => o && followHeld(o)),
        }
      : outcome;
  } finally {
    release?.();
  }
}

export interface SuggestedActionsOutcome {
  /** Saved and sent later by the drain, so the outcome is not known yet. */
  queued: boolean;
  summary: string | null;
  historyHead: HistoryEntryId | null;
  /** Sounds the server applied; 0 means the batch was a no-op (already handled). Null when it did not say. */
  appliedCount?: number | null;
  /** Lowers the server left as they are because nobody talks over them. */
  loweredToLeave?: number;
  /** Ids the server could not apply; they stay pending. */
  held?: string[];
  droppedChapterTitles?: readonly string[];
  /** See `ReviewOutcome.landing`. */
  landing?: Promise<SuggestedActionsOutcome | null>;
}

/**
 * Apply every listed sound's own suggested action in one undo step. With `revise`, change
 * `overrides` sounds of the batch just applied instead (it takes no `ids`).
 */
export async function applySuggestedActions(
  projectPath: string,
  ids: string[] | null,
  overrides: Record<string, string> = {},
  revise = false,
): Promise<SuggestedActionsOutcome> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.ApplySuggestedActions,
    {
      ...(ids ? { ids } : {}),
      ...(Object.keys(overrides).length ? { overrides } : {}),
      ...(revise ? { revise: true } : {}),
    },
  );
  return suggestedActionsOutcome(result);
}

function suggestedActionsOutcome(
  result: Record<string, unknown>,
): SuggestedActionsOutcome {
  if (result.queued === true) {
    const landing = landingOutcome(result, suggestedActionsOutcome);
    return {
      queued: true,
      summary: null,
      historyHead: null,
      ...(landing ? { landing } : {}),
    };
  }
  const command = result.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const done = isSuggestionRecord(payload) ? payload.result : null;
  const summary =
    isSuggestionRecord(done) && typeof done.summary === "string"
      ? done.summary
      : null;
  const record = isSuggestionRecord(done) ? done : {};
  const dropped = droppedChapterTitlesList(record.dropped_chapter_titles);
  return {
    queued: false,
    summary,
    historyHead: replyHistoryHead(result),
    appliedCount:
      typeof record.applied_count === "number" ? record.applied_count : null,
    loweredToLeave:
      typeof record.lowered_to_leave === "number" ? record.lowered_to_leave : 0,
    held: Array.isArray(record.held)
      ? record.held.filter((h): h is string => typeof h === "string")
      : [],
    ...(dropped.length ? { droppedChapterTitles: dropped } : {}),
  };
}

/** `queued`: saved and sent later by the drain, so the outcome is not known yet. */
export async function rejectEdits(
  projectPath: string,
  ids: string[],
): Promise<ReviewOutcome> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.RejectEdits,
    {
      ids,
    },
  );
  return reviewOutcome(result);
}

export type SourceRange = Readonly<{ start: number; end: number }>;

export type PendingEditBaseline = Readonly<
  Pick<PendingEditView, "track_id" | "type"> &
    SourceRange & { timebase: string }
>;

export function pendingEditBaseline(
  edit: Pick<
    PendingEditView,
    "track_id" | "type" | "timebase" | "source_start" | "source_end"
  >,
): PendingEditBaseline {
  if (edit.source_start == null || edit.source_end == null) {
    throw new Error("This proposal has no editable source bounds.");
  }
  return {
    track_id: edit.track_id,
    type: edit.type,
    timebase: edit.timebase ?? "source",
    start: edit.source_start,
    end: edit.source_end,
  };
}

export async function updatePendingEdit(
  projectPath: string,
  id: string,
  start: number,
  end: number,
  snap: boolean,
  trackIds: string[] | null | undefined,
  expected: PendingEditBaseline,
  opts?: { refusalInline?: true },
): Promise<{ queued: false } | { queued: true; commandId: string }> {
  const sent = submitDocumentCommand(
    projectPath,
    DocumentCommand.UpdatePendingEdit,
    {
      id,
      start,
      end,
      snap,
      ...(trackIds != null ? { track_ids: trackIds } : {}),
      expected,
    },
    opts?.refusalInline ? { refusalInline: true } : undefined,
  );
  if (useDawStore.getState().projectPath === projectPath) redisplayDrafts();
  const result = await sent;
  if (result.queued !== true) return { queued: false };
  if (typeof result.command_id !== "string" || !result.command_id) {
    throw new Error("Queued timing command is missing its identity");
  }
  return { queued: true, commandId: result.command_id };
}

export async function restoreAppliedEdit(
  projectPath: string,
  ids: readonly string[],
): Promise<HistoryEntryId | null> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.RestoreAppliedEdit,
    { ids: [...ids], dry_run: false },
  );
  // A guest's reply drops the command payload, so the server also sends the
  // conflicts at the top level.
  const command = reply.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const result = isSuggestionRecord(payload) ? payload.result : null;
  const conflicted =
    reply.restore_conflicts !== undefined ||
    (isSuggestionRecord(result) && result.status === "conflict");
  if (!conflicted) return replyHistoryHead(reply);
  const conflicts =
    reply.restore_conflicts ??
    (isSuggestionRecord(result) ? result.conflicts : undefined);
  const [first] = Array.isArray(conflicts) ? conflicts : [];
  throw new Error(
    isSuggestionRecord(first) && typeof first.message === "string"
      ? first.message
      : "This edit cannot be restored right now.",
  );
}

export type ClipFadeBaseline = Readonly<{
  fade_in_ms: number;
  fade_out_ms: number;
  fade_in_curve?: FadeCurve;
  fade_out_curve?: FadeCurve;
}>;

export function clipFadeBaseline(clip: ClipRow): ClipFadeBaseline {
  return {
    fade_in_ms: clip.fade_in_ms,
    fade_out_ms: clip.fade_out_ms,
    fade_in_curve: clipEdgeCurve(clip, "in"),
    fade_out_curve: clipEdgeCurve(clip, "out"),
  };
}

export async function setClipFade(
  projectPath: string,
  clipId: string,
  fadeInMs: number,
  fadeOutMs: number,
  expected: ClipFadeBaseline,
  curves: ClipFadeCurves = {},
): Promise<
  { queued: true; undo: null } | { queued: false; undo: HistoryEntryId | null }
> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetClipFade,
    {
      clip_id: clipId,
      fade_in_ms: fadeInMs,
      fade_out_ms: fadeOutMs,
      ...curves,
      expected: { ...expected },
    },
  );
  return reply.queued === true
    ? { queued: true, undo: null }
    : { queued: false, undo: replyHistoryHead(reply) };
}

export async function setClipsFade(
  projectPath: string,
  fades: ReadonlyArray<{
    clip_id: string;
    fade_in_ms: number;
    fade_out_ms: number;
    fade_in_curve?: FadeCurve;
    fade_out_curve?: FadeCurve;
    expected: ClipFadeBaseline;
  }>,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.SetClipsFade, {
      fades: fades.map((fade) => ({
        ...fade,
        expected: { ...fade.expected },
      })),
    }),
  );
}

export type ClipGainBaseline = Readonly<{ gain_db: number }>;
export type ClipAutoReductionBaseline = Readonly<{ auto_reduction: boolean }>;

export async function setClipGain(
  projectPath: string,
  clipId: string,
  gainDb: number,
  expected: ClipGainBaseline,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.SetClipGain, {
      clip_id: clipId,
      gain_db: gainDb,
      expected: { ...expected },
    }),
  );
}

export async function setClipAutoReduction(
  projectPath: string,
  clipId: string,
  autoReduction: boolean,
  expected: ClipAutoReductionBaseline,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.SetClipAutoReduction,
      {
        clip_id: clipId,
        auto_reduction: autoReduction,
        expected: { ...expected },
      },
    ),
  );
}

export async function setClipsGain(
  projectPath: string,
  gains: ReadonlyArray<{
    clip_id: string;
    gain_db: number;
    expected: ClipGainBaseline;
  }>,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.SetClipsGain, {
      gains: gains.map((gain) => ({
        ...gain,
        expected: { ...gain.expected },
      })),
    }),
  );
}

export async function trimClipEdge(
  projectPath: string,
  clipId: string,
  edge: TrimEdge,
  sourceSec: number,
  mode: EditMode,
  expectedToken: string,
): Promise<{ queued: boolean; undo: HistoryEntryId | null }> {
  const onDispatched = () => {
    if (useDawStore.getState().projectPath === projectPath) redisplayDrafts();
  };
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.TrimClipEdge,
    {
      clip_id: clipId,
      edge,
      source_sec: sourceSec,
      mode,
      expected_token: expectedToken,
    },
    { onDispatched },
  );
  return { queued: result.queued === true, undo: replyHistoryHead(result) };
}

export async function rollClipJoin(
  projectPath: string,
  leftClipId: string,
  rightClipId: string,
  deltaSec: number,
  expectedToken: string,
): Promise<{ queued: boolean }> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.RollClipJoin,
    {
      left_clip_id: leftClipId,
      right_clip_id: rightClipId,
      delta_sec: deltaSec,
      expected_token: expectedToken,
    },
  );
  return { queued: result.queued === true };
}

export async function moveClips(
  projectPath: string,
  clips: Array<{
    clip_id: string;
    timeline_start: number;
    track_id: string;
  }>,
  timesHeadId: HistoryEntryId | null,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.MoveClips, {
      clips,
      ...(timesHeadId === null ? {} : { times_head_id: timesHeadId }),
    }),
  );
}

/** Set a join's mode and both edge fades in one undo step. */
export async function setClipJoin(
  projectPath: string,
  leftClipId: string,
  rightClipId: string,
  mode: string,
  lengthMs?: number | null,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.SetClipJoin, {
    left_clip_id: leftClipId,
    right_clip_id: rightClipId,
    mode,
    ...(lengthMs == null ? {} : { length_ms: lengthMs }),
  });
}

/**
 * How many joins needed a fade, read from the host's reply; null when the
 * reply carries no count (a queued write), so the caller says nothing.
 */
export async function applyFadeRecommendations(
  projectPath: string,
  trackId?: string | null,
): Promise<number | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.ApplyFadeRecommendations,
    {
      track_id: trackId ?? null,
    },
  );
  const command = result.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const done = isSuggestionRecord(payload) ? payload.result : null;
  const count = isSuggestionRecord(done) ? done.recommendation_count : null;
  return typeof count === "number" && Number.isSafeInteger(count) && count >= 0
    ? count
    : null;
}

export async function setEffectBypass(
  projectPath: string,
  trackId: string,
  effectIndex: number,
  bypass: boolean,
  picked: { effect: string; params?: Record<string, unknown> },
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.SetEffectBypass, {
    track_id: trackId,
    effect_index: effectIndex,
    bypass,
    effect: picked.effect,
    effect_params: picked.params,
  });
}

export async function setEnvelope(
  projectPath: string,
  trackId: string,
  points: AutomationPoint[],
  expectedPoints: AutomationPoint[],
): Promise<HistoryEntryId | null> {
  let result: Record<string, unknown>;
  try {
    result = await submitDocumentCommand(
      projectPath,
      DocumentCommand.SetEnvelope,
      {
        track_id: trackId,
        points,
        // Echo the store's points verbatim: the host compares floats exactly.
        expected_points: expectedPoints,
        ...readNow(),
      },
    );
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      // Load the host's current points so redoing the edit uses a fresh baseline.
      await refreshProjectPhase(projectPath, "envelopes").catch(
        () => undefined,
      );
    }
    throw error;
  }
  if (result.queued === true) {
    // Show the queued edit, and make it the next edit's baseline: replay
    // applies queued commands in order, so the host will hold these points.
    // The envelope draft the submit began still holds them.
    if (useDawStore.getState().projectPath === projectPath) redisplayDrafts();
  }
  return replyHistoryHead(result);
}

/**
 * Plan "Duck music under speech" without writing: the tracks it would change
 * and the token that lets the apply refuse a project that moved on. Sent
 * straight to the host, not queued: it saves nothing and never replays.
 * A refusal throws an `ApiError` carrying the host's code.
 */
export async function previewDucking(
  projectPath: string,
  signal?: AbortSignal,
): Promise<DuckingPlan> {
  const body = {
    client_id: documentClientId(),
    command_id: newCommandId(),
    type: DocumentCommand.ApplyDucking,
    payload: { dry_run: true, include_points: false },
  };
  const reply = await postHostDocumentCommand(projectPath, body, signal);
  if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  if (!reply.ok) throw reply.failure;
  return duckingPlan(commandResult(reply.data));
}

/**
 * Duck every music track under speech, writing the plan the person saw. A
 * `planToken` from `previewDucking` makes the host refuse (409) when the
 * project changed since; without one the host plans and applies in one step.
 * One undo step for every track.
 */
export async function applyDuckingCommand(
  projectPath: string,
  planToken?: string,
): Promise<DuckingOutcome> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.ApplyDucking,
    planToken === undefined ? {} : { expected_plan_token: planToken },
  );
  if (reply.queued === true)
    return {
      planToken: planToken ?? "",
      depthDb: 0,
      tracks: [],
      applied: false,
      historyHead: null,
      queued: true,
    };
  const result = commandResult(reply);
  return {
    ...duckingPlan(result),
    applied: isSuggestionRecord(result) && result.applied === true,
    historyHead: replyHistoryHead(reply),
    queued: false,
  };
}

export async function splitAtTime(
  projectPath: string,
  atTime: number,
  trackIds?: string[] | null,
  reason?: string | null,
  extraAtTimes?: readonly number[],
): Promise<SplitOutcome> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SplitAtTime,
    {
      at_time: atTime,
      track_ids: trackIds ?? null,
      reason: reason ?? null,
      ...(extraAtTimes?.length ? { extra_at_times: [...extraAtTimes] } : {}),
      ...readNow(),
    },
  );
  return splitOutcome(reply, trackIds);
}

export async function refreshProjectPhase(
  projectPath: string,
  _phase: "envelopes" | "detail",
): Promise<void> {
  if (useDawStore.getState().projectPath !== projectPath) return;
  const scope = activateDocumentScope(projectPath);
  const snapshot = await loadDocumentState(projectPath, "full");
  if (isCurrentDocumentScope(scope)) applyDocumentSnapshot(snapshot, { scope });
}

export type HistoryCommandType = Parameters<typeof submitLiveHistoryCommand>[1];

export { submitLiveHistoryCommand };
