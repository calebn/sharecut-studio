import { DocumentCommand } from "../types/documentCommands.generated";
import { type HistoryEntryId, parseHistoryEntryId } from "../types/project";
import { type HeldCut, type ReviewOutcome } from "../utils/pendingReviewPass";

/** True when `value` is a plain object record from a document command reply. */
export function isSuggestionRecord(
  value: unknown,
): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A queued reply that will still be answered, read the way an immediate one is. */
export function landingOutcome<T>(
  result: Record<string, unknown>,
  read: (data: Record<string, unknown>) => T,
) {
  const landing = result.landing as
    | Promise<Record<string, unknown> | null>
    | undefined;
  if (!landing) return {};
  const whenMeasuring = result.whenMeasuring as Promise<boolean> | undefined;
  return {
    ...(whenMeasuring ? { whenMeasuring } : {}),
    landing: landing.then((data) => (data ? read(data) : null)),
  };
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

export function commandResult(reply: Record<string, unknown>): unknown {
  const command = reply.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  return isSuggestionRecord(payload) ? payload.result : null;
}

/** The chapters that a command's own reply says it took out. */
export function replyDroppedChapters(reply: Record<string, unknown>): string[] {
  const result = commandResult(reply);
  return isSuggestionRecord(result)
    ? droppedChapterTitlesList(result.dropped_chapter_titles)
    : [];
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
            ...(typeof row.code === "string" ? { code: row.code } : {}),
          },
        ]
      : [],
  );
}

export function droppedChapterTitlesList(value: unknown): string[] {
  return Array.isArray(value) &&
    value.length > 0 &&
    value.every((title) => typeof title === "string")
    ? [...value]
    : [];
}

export function reviewOutcome(result: Record<string, unknown>): ReviewOutcome {
  if (result.queued === true) {
    return {
      queued: true,
      count: null,
      historyHead: null,
      held: [],
      ...landingOutcome(result, reviewOutcome),
    };
  }
  const review = result.review_result;
  const count = isSuggestionRecord(review) ? review.count : null;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0)
    throw new Error("The review reply is missing its affected edit count.");
  const dropped =
    count > 0 && isSuggestionRecord(review)
      ? droppedChapterTitlesList(review.dropped_chapter_titles)
      : [];
  return {
    queued: false,
    count,
    historyHead: replyHistoryHead(result),
    held: heldOf(review),
    ...(dropped.length ? { droppedChapterTitles: dropped } : {}),
  };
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
  /** The plan writes no dip, only takes the earlier ones out: nobody is heard there. */
  removesDips?: true;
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

export function duckingPlan(result: unknown): DuckingPlan {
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
              ...(row.changed === true && row.regions === 0
                ? { removesDips: true as const }
                : {}),
            },
          ]
        : [],
    ),
  };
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

export function splitOutcome(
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

export interface RippleDeleteClipsOutcome {
  undo: HistoryEntryId | null;
  droppedChapterTitles: readonly string[];
}

export function rippleDeleteClipsOutcome(
  reply: Record<string, unknown>,
): RippleDeleteClipsOutcome {
  const undo = replyHistoryHead(reply);
  const command = reply.command;
  const payload = isSuggestionRecord(command) ? command.payload : null;
  const result = isSuggestionRecord(payload) ? payload.result : null;
  const valid =
    reply.ok === true &&
    reply.type === "Applied" &&
    undo !== null &&
    reply.queued !== true &&
    reply.idempotent !== true &&
    reply.dry_run !== true &&
    !reply.needs_confirmation &&
    !reply.unchanged &&
    reply.status !== "unchanged" &&
    reply.status !== "needs_confirmation" &&
    isSuggestionRecord(command) &&
    command.type === DocumentCommand.DeleteClip &&
    isSuggestionRecord(payload) &&
    payload.dry_run !== true &&
    isSuggestionRecord(result) &&
    !result.needs_confirmation &&
    !result.unchanged &&
    result.status !== "unchanged" &&
    result.status !== "needs_confirmation" &&
    result.operation === "ripple_delete_clips" &&
    result.mode === "ripple";
  const titles = valid ? result.dropped_chapter_titles : null;
  return {
    undo,
    droppedChapterTitles: droppedChapterTitlesList(titles),
  };
}

export type RoomToneBedOutcome =
  | { done: true; historyHead: HistoryEntryId | null }
  | { done: false; reason: string };

export function roomToneBedOutcome(
  reply: Record<string, unknown>,
  doneKey: "extracted" | "cleared" | "replaced" | "kept",
): RoomToneBedOutcome {
  const result = commandResult(reply);
  if (!isSuggestionRecord(result))
    throw new Error("The room tone reply is missing its result.");
  if (result[doneKey] === true)
    return { done: true, historyHead: replyHistoryHead(reply) };
  return {
    done: false,
    reason: typeof result.reason === "string" ? result.reason : "unknown",
  };
}
