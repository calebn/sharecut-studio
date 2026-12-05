import {
  applyDocumentSnapshot,
  redisplayDrafts,
} from "../document/applyDocumentUpdate";
import {
  activateDocumentScope,
  type DocumentScope,
  isCurrentDocumentScope,
} from "../document/authorityState";
import {
  type DocumentCommandOptions,
  type HistoryCommandType,
  submitLiveHistoryCommand,
  submitQueuedDocumentCommand,
} from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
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
  parseHistoryEntryId,
} from "../types/project";
import { ApiError } from "../utils/apiError";
import type { EditMode, TrimEdge } from "../utils/clipEdgePreview";
import { documentClientId, newCommandId } from "../utils/documentClient";
import { type ClipFadeCurves, clipEdgeCurve } from "../utils/fadeCurves";
import { type HeldCut, type ReviewOutcome } from "../utils/pendingReviewPass";
import { toastCopy } from "../utils/toastCatalog";
import { postHostDocumentCommand } from "./documentTransport";
import { apiFetch, HOST_KEY } from "./http";
import { loadDocumentState } from "./project";

/** Wire shape for a guarded transcript command's optional stale-text guard. */
function withExpectedText(expectedText?: string | null): {
  expected_text?: string;
} {
  return expectedText == null ? {} : { expected_text: expectedText };
}

export async function submitDocumentCommand(
  projectPath: string,
  type: DocumentCommandType,
  payload: Record<string, unknown> = {},
  opts?: DocumentCommandOptions,
): Promise<Record<string, unknown>> {
  return submitQueuedDocumentCommand(projectPath, type, payload, opts);
}

export type HistoryMoveOptions = {
  rerender?: boolean;
  scope: DocumentScope;
  /**
   * The head the caller saw (`history.head_id`, `root` before any entry).
   * Required: the server refuses (`history_stale`) once it is not the head.
   */
  expectedHeadId: HistoryEntryId;
};

async function moveHistoryHead(
  type: HistoryCommandType,
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  const result = await submitLiveHistoryCommand(
    projectPath,
    type,
    {
      rerender: opts.rerender ?? false,
      expected_head_id: opts.expectedHeadId,
    },
    opts.scope,
  );
  if (result.guest_step === true) {
    const msg = toastCopy(
      type === DocumentCommand.UndoHistory
        ? "api.undidGuestChange"
        : "api.redidGuestChange",
    );
    useDawStore.getState().announceStatus(msg);
  }
  return replyHistoryHead(result);
}

/** Undo while the captured document opening remains current. */
export function undoHistory(
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  return moveHistoryHead(DocumentCommand.UndoHistory, projectPath, opts);
}

/** Redo while the captured document opening remains current. */
export function redoHistory(
  projectPath: string,
  opts: HistoryMoveOptions,
): Promise<HistoryEntryId | null> {
  return moveHistoryHead(DocumentCommand.RedoHistory, projectPath, opts);
}

/**
 * The history entry a command's own reply says it left at the head, read under
 * the server's lock with the change. Null when the command moved no history, or
 * was queued, so a toast never offers to undo someone else's change.
 */
export function replyHistoryHead(
  result: Record<string, unknown>,
): HistoryEntryId | null {
  return parseHistoryEntryId(result.history_head_id);
}

function reviewOutcome(result: Record<string, unknown>): ReviewOutcome {
  if (result.queued === true)
    return { queued: true, count: null, historyHead: null, held: [] };
  const review = result.review_result;
  const count = isSuggestionRecord(review) ? review.count : null;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0)
    throw new Error("The review reply is missing its affected edit count.");
  return {
    queued: false,
    count,
    historyHead: replyHistoryHead(result),
    held: heldOf(review),
  };
}

const UNDESCRIBED_HOLD = "it could not be applied";

/** Cuts Approve all left pending, each with the reason the list can show. */
function heldOf(review: unknown): HeldCut[] {
  const held = isSuggestionRecord(review) ? review.held : null;
  if (!Array.isArray(held)) return [];
  return held.flatMap((row): HeldCut[] =>
    isSuggestionRecord(row) &&
    typeof row.id === "string" &&
    typeof row.label === "string"
      ? [
          {
            id: row.id,
            label: row.label,
            reason:
              typeof row.reason === "string" && row.reason !== ""
                ? row.reason
                : UNDESCRIBED_HOLD,
          },
        ]
      : [],
  );
}

export async function approveEdits(
  projectPath: string,
  ids: string[],
  holdBlocked = false,
  refineRecoveryInline = false,
  opts?: { skipUnsure?: true },
): Promise<ReviewOutcome> {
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
  return reviewOutcome(result);
}

export async function waiveTranscriptRefine(
  projectPath: string,
  reason: string,
): Promise<{ updated_at: string | null }> {
  const response = await apiFetch(
    HOST_KEY,
    { host: "/api/transcript/refine/waive" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, reason }),
    },
  );
  return (await response.json()) as { updated_at: string | null };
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
  if (result.queued === true)
    return { queued: true, summary: null, historyHead: null };
  const command = result.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const done = isSuggestionRecord(payload) ? payload.result : null;
  const summary =
    isSuggestionRecord(done) && typeof done.summary === "string"
      ? done.summary
      : null;
  const record = isSuggestionRecord(done) ? done : {};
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

function isSuggestionRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export async function updatePendingEdit(
  projectPath: string,
  id: string,
  start: number,
  end: number,
  snap = true,
  trackIds?: string[] | null,
  expected?: PendingEditBaseline,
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
      ...(expected ? { expected } : {}),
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
): Promise<void> {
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
  const resultConflicted =
    isSuggestionRecord(result) && result.status === "conflict";
  if (reply.restore_conflicts === undefined && !resultConflicted) return;
  const conflicts = Array.isArray(reply.restore_conflicts)
    ? reply.restore_conflicts
    : isSuggestionRecord(result)
      ? result.conflicts
      : undefined;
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
  const sent = submitDocumentCommand(
    projectPath,
    DocumentCommand.TrimClipEdge,
    {
      clip_id: clipId,
      edge,
      source_sec: sourceSec,
      mode,
      expected_token: expectedToken,
    },
  );
  // The command begins its `trim` draft before it first awaits, so showing the
  // drafts now keeps the trim on screen while it waits for the server or the queue.
  if (useDawStore.getState().projectPath === projectPath) redisplayDrafts();
  const result = await sent;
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
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.MoveClips, {
      clips,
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
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.SetEffectBypass, {
    track_id: trackId,
    effect_index: effectIndex,
    bypass,
  });
}

/**
 * Send a transcript correction. On a 409 (the words changed since the caller
 * captured `expected_text`), load the host's current transcript words (the
 * `detail` phase) into the store before rethrowing, as `setEnvelope` does for
 * envelopes. The word Inspector then re-captures its baseline from them,
 * so Apply again retries against the current text (#746).
 */
async function submitTranscriptCorrection(
  projectPath: string,
  type:
    | typeof DocumentCommand.CorrectTranscriptWord
    | typeof DocumentCommand.CorrectTranscriptPhrase,
  payload: Record<string, unknown>,
): Promise<HistoryEntryId | null> {
  let result: Record<string, unknown>;
  try {
    result = await submitDocumentCommand(projectPath, type, payload);
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      await refreshProjectPhase(projectPath, "detail").catch(() => undefined);
    }
    throw error;
  }
  return replyHistoryHead(result);
}

export async function correctTranscriptWord(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  text: string,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  return submitTranscriptCorrection(
    projectPath,
    DocumentCommand.CorrectTranscriptWord,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      text,
      ...withExpectedText(expectedText),
    },
  );
}

export async function correctTranscriptPhrase(
  projectPath: string,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  text: string,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  return submitTranscriptCorrection(
    projectPath,
    DocumentCommand.CorrectTranscriptPhrase,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      start_word_index: startWordIndex,
      end_word_index: endWordIndex,
      text,
      ...withExpectedText(expectedText),
    },
  );
}

export async function setTranscriptWordSuppressed(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  suppressed: boolean,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordSuppressed,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      suppressed,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
}

export async function setTranscriptWordAutomatic(
  projectPath: string,
  trackId: string,
  wordIndex: number,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordAutomatic,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      word_index: wordIndex,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
}

export async function setTranscriptWordsIgnored(
  projectPath: string,
  trackId: string,
  startWordIndex: number,
  endWordIndex: number,
  ignored: boolean,
  expectedText?: string | null,
  sourceId?: string | null,
): Promise<HistoryEntryId | null> {
  const result = await submitDocumentCommand(
    projectPath,
    DocumentCommand.SetTranscriptWordsIgnored,
    {
      track_id: trackId,
      ...(sourceId != null ? { source_id: sourceId } : {}),
      start_word_index: startWordIndex,
      end_word_index: endWordIndex,
      ignored,
      ...withExpectedText(expectedText),
    },
  );
  return replyHistoryHead(result);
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

/** One music track's share of a ducking plan. */
export type DuckingTrackPlan = {
  trackId: string;
  /** The saved dips differ from what the plan would write. */
  changed: boolean;
  /** Dips the earlier run wrote that this plan replaces. */
  replacedEarlierDips: number;
  /** The plan thinned its dips to fit the point limit. */
  simplified: boolean;
};

/** What a ducking run would write, from the host's dry run or the apply reply. */
export type DuckingPlan = {
  planToken: string;
  depthDb: number;
  tracks: DuckingTrackPlan[];
};

export type DuckingOutcome = DuckingPlan & {
  applied: boolean;
  /** The entry the apply left at the head; null when nothing changed or the send was queued. */
  historyHead: HistoryEntryId | null;
  /** The host was out of reach, so the send waits in the queue. */
  queued: boolean;
};

function duckingPlan(result: unknown): DuckingPlan {
  const rows = isSuggestionRecord(result) ? result.tracks : null;
  if (
    !isSuggestionRecord(result) ||
    typeof result.plan_token !== "string" ||
    typeof result.depth_db !== "number" ||
    !Array.isArray(rows)
  )
    throw new Error("The ducking reply is missing its plan.");
  return {
    planToken: result.plan_token,
    depthDb: result.depth_db,
    tracks: rows.flatMap((row): DuckingTrackPlan[] =>
      isSuggestionRecord(row) && typeof row.track_id === "string"
        ? [
            {
              trackId: row.track_id,
              changed: row.changed === true,
              replacedEarlierDips:
                typeof row.replaced_generated === "number"
                  ? row.replaced_generated
                  : 0,
              simplified: row.coarsened === true,
            },
          ]
        : [],
    ),
  };
}

function commandResult(reply: Record<string, unknown>): unknown {
  const command = reply.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  return isSuggestionRecord(payload) ? payload.result : null;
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

async function refreshProjectPhase(
  projectPath: string,
  _phase: "envelopes" | "detail",
): Promise<void> {
  if (useDawStore.getState().projectPath !== projectPath) return;
  const scope = activateDocumentScope(projectPath);
  const snapshot = await loadDocumentState(projectPath, "full");
  if (isCurrentDocumentScope(scope)) applyDocumentSnapshot(snapshot, { scope });
}

export async function addChapter(
  projectPath: string,
  time: number,
  title: string,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.AddChapter, {
      time,
      title,
    }),
  );
}

export async function updateChapter(
  projectPath: string,
  oldTime: number,
  oldTitle: string,
  time: number,
  title: string,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.UpdateChapter, {
    old_time: oldTime,
    old_title: oldTitle,
    time,
    title,
  });
}

export async function deleteChapter(
  projectPath: string,
  time: number,
  title: string,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.DeleteChapter, {
    time,
    title,
  });
}

export async function addSocialClip(
  projectPath: string,
  trackId: string,
  start: number,
  end: number,
  title?: string | null,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.AddSocialClip, {
    track_id: trackId,
    start,
    end,
    title: title ?? null,
  });
}

export async function updateSocialClip(
  projectPath: string,
  id: string,
  start: number,
  end: number,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.UpdateSocialClip, {
    id,
    start,
    end,
  });
}

/** Host only. Keeps approved and manual clips and replaces the rest of the candidates. */
export async function proposeSocialClips(
  projectPath: string,
  opts: { platform?: string; maxClips?: number } = {},
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.ProposeSocialClips, {
    ...(opts.platform !== undefined && { platform: opts.platform }),
    ...(opts.maxClips !== undefined && { max_clips: opts.maxClips }),
  });
}

/** Host only. An empty title clears it; a field left out stays as it is. */
export async function updateSocialClipDetails(
  projectPath: string,
  id: string,
  details: { title?: string; approved?: boolean },
): Promise<void> {
  await submitDocumentCommand(
    projectPath,
    DocumentCommand.UpdateSocialClipDetails,
    { id, ...details },
  );
}

export async function deleteSocialClip(
  projectPath: string,
  id: string,
): Promise<HistoryEntryId | null> {
  const reply = await submitDocumentCommand(
    projectPath,
    DocumentCommand.DeleteSocialClip,
    { id },
  );
  return reply ? replyHistoryHead(reply) : null;
}

type SplitTimes = readonly [number, ...number[]];
export type SplitPiece = Readonly<{ id: string; trackId: string }>;

export type SplitOutcome =
  | {
      kind: "split";
      times: SplitTimes;
      undo: HistoryEntryId | null;
      pieces: readonly SplitPiece[] | null;
    }
  | { kind: "suggested"; times: SplitTimes }
  | { kind: "queued" }
  | { kind: "unavailable" };

function isSplitTimes(value: unknown): value is SplitTimes {
  return (
    Array.isArray(value) &&
    value.length > 0 &&
    value.every(
      (time) => typeof time === "number" && Number.isFinite(time) && time >= 0,
    )
  );
}

function splitPieces(
  value: unknown,
  targetTracks?: readonly string[] | null,
): readonly SplitPiece[] | null {
  if (!Array.isArray(value) || value.length === 0) return null;
  const ids = new Set<string>();
  const pieces: SplitPiece[] = [];
  for (const row of value) {
    if (
      !isSuggestionRecord(row) ||
      Object.keys(row).length !== 2 ||
      typeof row.track_id !== "string" ||
      !row.track_id ||
      typeof row.clip_id !== "string" ||
      !row.clip_id ||
      ids.has(row.clip_id) ||
      (targetTracks?.length && !targetTracks.includes(row.track_id))
    )
      return null;
    ids.add(row.clip_id);
    pieces.push({ id: row.clip_id, trackId: row.track_id });
  }
  return targetTracks?.length
    ? [...pieces].sort(
        (a, b) =>
          targetTracks.indexOf(a.trackId) - targetTracks.indexOf(b.trackId),
      )
    : pieces;
}

function splitOutcome(
  reply: Record<string, unknown>,
  targetTracks?: readonly string[] | null,
): SplitOutcome {
  if (reply.queued === true) return { kind: "queued" };
  const outcome = reply.split_outcome;
  if (!isSuggestionRecord(outcome) || !isSplitTimes(outcome.times)) {
    return { kind: "unavailable" };
  }
  if (outcome.kind === "suggested") {
    return { kind: "suggested", times: outcome.times };
  }
  if (outcome.kind === "split") {
    return {
      kind: "split",
      times: outcome.times,
      undo: replyHistoryHead(reply),
      pieces: splitPieces(outcome.pieces, targetTracks),
    };
  }
  return { kind: "unavailable" };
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
    },
  );
  return splitOutcome(reply, trackIds);
}

export async function deleteClips(
  projectPath: string,
  clipIds: string[],
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.DeleteClip, {
      clip_ids: clipIds,
      mode: "gap",
    }),
  );
}

export async function rippleDeleteClips(
  projectPath: string,
  clipIds: string[],
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.DeleteClip, {
      clip_ids: clipIds,
      mode: "ripple",
    }),
  );
}

export async function duplicateSegment(
  projectPath: string,
  sourceStart: number,
  sourceEnd: number,
  insertAt: number,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.DuplicateSegment, {
      source_start: sourceStart,
      source_end: sourceEnd,
      insert_at: insertAt,
    }),
  );
}

export async function moveSegment(
  projectPath: string,
  sourceStart: number,
  sourceEnd: number,
  insertAt: number,
): Promise<void> {
  await submitDocumentCommand(projectPath, DocumentCommand.MoveSegment, {
    source_start: sourceStart,
    source_end: sourceEnd,
    insert_at: insertAt,
  });
}

export async function pasteSegment(
  projectPath: string,
  insertAt: number,
  duration: number,
  extracts: Array<Record<string, unknown>>,
): Promise<HistoryEntryId | null> {
  return replyHistoryHead(
    await submitDocumentCommand(projectPath, DocumentCommand.PasteSegment, {
      insert_at: insertAt,
      duration,
      extracts,
      mode: "ripple",
    }),
  );
}

/** Reload project view after a document-plane mutation. */
export async function addTrackCommand(
  projectPath: string,
  opts?: {
    track_id?: string;
    label?: string;
    role?: string;
    speaker?: string;
  },
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.AddTrack, {
    ...(opts ?? {}),
  });
}

export async function setTrackMediaCommand(
  projectPath: string,
  trackId: string,
  relPath: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMedia, {
    track_id: trackId,
    rel_path: relPath,
  });
}

export async function renameProjectCommand(
  projectPath: string,
  name: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.RenameProject, {
    name,
  });
}

/** Name a landed record session; an empty name clears it back to the default heading. */
export async function setRecordSessionNameCommand(
  projectPath: string,
  sessionId: string,
  name: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.SetRecordSessionName,
    { session_id: sessionId, name },
  );
}

/** Place a pending staged record session; the reply may carry `needs_confirmation` for a held replace. */
export async function acceptSessionSuggestionCommand(
  projectPath: string,
  suggestionId: string,
  options: { takeIndex?: number; overrideAudioChecks?: boolean } = {},
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.AcceptSessionSuggestion,
    {
      suggestion_id: suggestionId,
      ...(options.takeIndex === undefined
        ? {}
        : { take_index: options.takeIndex }),
      override_audio_checks: options.overrideAudioChecks ?? false,
    },
  );
}

/** Skip a pending staged record session; its sources stay registered. */
export async function skipSessionSuggestionCommand(
  projectPath: string,
  suggestionId: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(
    projectPath,
    DocumentCommand.SkipSessionSuggestion,
    { suggestion_id: suggestionId },
  );
}

/** Pick the take Accept places for a pending replace. */
export async function selectSessionTakeCommand(
  projectPath: string,
  suggestionId: string,
  takeIndex: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SelectSessionTake, {
    suggestion_id: suggestionId,
    take_index: takeIndex,
  });
}

export async function setTrackMetaCommand(
  projectPath: string,
  trackId: string,
  opts: { label?: string; role?: string; speaker?: string },
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMeta, {
    track_id: trackId,
    ...opts,
  });
}

export async function setTrackFaderCommand(
  projectPath: string,
  trackId: string,
  faderDb: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackFader, {
    track_id: trackId,
    fader_db: faderDb,
  });
}

/** Sets the episode's Longest automatic join fade; null returns it to the app default. */
export async function setJoinFadeLimitCommand(
  projectPath: string,
  ms: number | null,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetJoinFadeLimit, {
    ms,
  });
}

export async function setTrackMuteCommand(
  projectPath: string,
  trackId: string,
  muted: boolean,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.SetTrackMute, {
    track_id: trackId,
    muted,
  });
}

export async function removeTrackCommand(
  projectPath: string,
  trackId: string,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.RemoveTrack, {
    track_id: trackId,
  });
}

export type RoomToneBedOutcome =
  | { done: true; historyHead: HistoryEntryId | null }
  | { done: false; reason: string };

function roomToneBedOutcome(
  reply: Record<string, unknown>,
  doneKey: "extracted" | "cleared",
): RoomToneBedOutcome {
  const command = reply.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const result = isSuggestionRecord(payload) ? payload.result : null;
  if (!isSuggestionRecord(result))
    throw new Error("The room tone reply is missing its result.");
  if (result[doneKey] === true)
    return { done: true, historyHead: replyHistoryHead(reply) };
  return {
    done: false,
    reason: typeof result.reason === "string" ? result.reason : "unknown",
  };
}

/** Cut a room-tone bed for the track from its own quiet stretch; one undo step. */
export async function extractRoomToneBedCommand(
  projectPath: string,
  trackId: string,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.ExtractRoomToneBed,
      { track_id: trackId },
    ),
    "extracted",
  );
}

/** Take the track's extracted bed off (a recorded bed stays); one undo step. */
export async function clearExtractedRoomToneBedCommand(
  projectPath: string,
  trackId: string,
): Promise<RoomToneBedOutcome> {
  return roomToneBedOutcome(
    await submitDocumentCommand(
      projectPath,
      DocumentCommand.ClearExtractedRoomToneBed,
      { track_id: trackId },
    ),
    "cleared",
  );
}

export async function reorderTrackCommand(
  projectPath: string,
  trackId: string,
  index: number,
): Promise<Record<string, unknown>> {
  return submitDocumentCommand(projectPath, DocumentCommand.ReorderTrack, {
    track_id: trackId,
    index,
  });
}
