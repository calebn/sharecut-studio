import { MAX_KEEPER_SEGMENTS } from "../types/limits.generated";
import { capitalize, plural } from "../utils/format";
import type { RecordParticipant, RecordSegmentAck, TakeState } from "./types";

/**
 * Where one segment of a participant's full-quality recording stands. A
 * segment is saved once the project holds the verified file (file ACK); landing
 * it on the timeline is a separate step the take row reports (Retry on failure).
 */
export type SaveState = "saving" | "saved";

export const SAVE_STATE_COPY = {
  saving: "Saving to project…",
  saved: "Saved to project",
} as const satisfies Record<SaveState, string>;

export type SegmentSave = {
  /** Zero-based, as the server counts takes. */
  take: number;
  /** Zero-based, as the server counts segments. */
  segment: number;
  state: SaveState;
  /** Chunks acknowledged and expected, while the total is known and saving. */
  chunks: { acked: number; total: number } | null;
  landFailed: boolean;
};

/** One host status row: a participant's segment with its take and segment index. */
export type SegmentAckRow = RecordSegmentAck & {
  take_index: number;
  segment_index: number;
};

export function excludedIndices(excluded?: readonly number[]): Set<number> {
  return new Set(
    Array.isArray(excluded)
      ? excluded.filter(
          (index) =>
            Number.isSafeInteger(index) &&
            index >= 0 &&
            index < MAX_KEEPER_SEGMENTS,
        )
      : [],
  );
}

export function inferredGuestSegments(
  take: TakeState,
  person: RecordParticipant,
): number {
  const since = person.consented_wall_ms ?? 0;
  const resumes = take.pauses.filter(
    (entry) =>
      entry.resume_wall_ms != null &&
      entry.resume_wall_ms !== take.stopped_wall_ms &&
      entry.resume_wall_ms >= since,
  );
  return Math.min(MAX_KEEPER_SEGMENTS, 1 + resumes.length);
}

/** A late exclusion must not close the slot a guest still owes after Resume. */
export function expectedSegments(
  take: TakeState | undefined,
  id: string,
  person: RecordParticipant | undefined,
) {
  return (
    take?.segment_reports?.[id] ??
    (take?.excluded_segments?.[id]?.length && person?.role === "guest"
      ? inferredGuestSegments(take, person)
      : undefined)
  );
}

export function noFileExpected(
  take: TakeState | undefined,
  id: string,
  person: RecordParticipant | undefined,
): boolean {
  const count = expectedSegments(take, id, person);
  const excluded = take?.excluded_segments?.[id];
  return (
    (count !== undefined || excludedIndices(excluded).size > 0) &&
    coversAllSegments([], count, excluded)
  );
}

function coversAllSegments(
  indices: readonly number[],
  reportedCount = 0,
  excluded?: readonly number[],
): boolean {
  // An upload or exclusion can arrive before the segment report.
  const observed = excludedIndices(excluded);
  for (const index of indices) observed.add(index);
  let expected = reportedCount;
  for (const index of observed) expected = Math.max(expected, index + 1);
  return observed.size === expected;
}

export function segmentCoverage(
  rows: readonly SegmentAckRow[],
  reportedCount = 0,
  excluded?: readonly number[],
) {
  const complete = coversAllSegments(
    rows.map((row) => row.segment_index),
    reportedCount,
    excluded,
  );
  const hasAllRows = complete && rows.length > 0;
  return {
    complete,
    fileAck: hasAllRows && rows.every((row) => row.file_ack),
    landed: hasAllRows && rows.every((row) => row.landed),
  };
}

type OwnTakeSaveLine =
  | { kind: "saved" }
  | { kind: "saving-indeterminate" }
  | { kind: "saving"; done: number; total: number };

export function ownTakeSaveLine(
  saves: readonly SegmentSave[],
  reportedCount?: number,
  excluded?: readonly number[],
): OwnTakeSaveLine {
  if (
    !coversAllSegments(
      saves.map((save) => save.segment),
      reportedCount,
      excluded,
    )
  ) {
    return { kind: "saving-indeterminate" };
  }
  if (saves.length > 0 && saves.every((save) => save.state === "saved")) {
    return { kind: "saved" };
  }
  const total = saves.reduce((sum, save) => sum + (save.chunks?.total ?? 0), 0);
  const done = saves.reduce((sum, save) => sum + (save.chunks?.acked ?? 0), 0);
  return total > 0
    ? { kind: "saving", done, total }
    : { kind: "saving", done: 0, total: 1 };
}

/**
 * `fresh` replaces the same segment in `known`; a known segment this pass has
 * not reached yet stays listed, so the list never drops a row mid-pass.
 */
export function mergeSegmentSaves(
  known: readonly SegmentSave[],
  fresh: readonly SegmentSave[],
): SegmentSave[] {
  const key = (save: SegmentSave) => `${save.take}:${save.segment}`;
  const seen = new Set(fresh.map(key));
  return [...known.filter((save) => !seen.has(key(save))), ...fresh].sort(
    (a, b) => a.take - b.take || a.segment - b.segment,
  );
}

/** `take 1 segment 2`, one-based for people. */
export function segmentLabel(
  save: Pick<SegmentSave, "take" | "segment">,
): string {
  return `take ${save.take + 1} segment ${save.segment + 1}`;
}

/** The status after the colon: the state, then what else the person can act on. */
export function segmentStatusText(save: SegmentSave): string {
  if (save.state === "saved") {
    return save.landFailed
      ? `${SAVE_STATE_COPY.saved}. Landing failed. Use Retry on the take.`
      : SAVE_STATE_COPY.saved;
  }
  return save.chunks
    ? `${SAVE_STATE_COPY.saving} ${save.chunks.acked} of ${save.chunks.total} ${plural(save.chunks.total, "chunk")}`
    : SAVE_STATE_COPY.saving;
}

export type SaveLine = {
  key: string;
  /** The visible line, chunk counts included. */
  text: string;
  state: SaveState;
  /** What a screen reader hears on a state change: the same line with no chunk counts. */
  announce: string;
};

/**
 * The polite announcement for lines whose state changed since `prev`. A
 * segment announces when it starts saving and when it finishes, never as its
 * chunk count moves, and never for a state the person did not watch change.
 */
export function saveAnnouncement(
  prev: ReadonlyMap<string, SaveState>,
  lines: readonly SaveLine[],
): string {
  return lines
    .filter((line) => {
      const before = prev.get(line.key);
      return line.state === "saving"
        ? before === undefined
        : before === "saving";
    })
    .map((line) => line.announce)
    .join(". ");
}

/** The signed-in participant's own segments, one line each. */
export function ownSaveLines(segments: readonly SegmentSave[]): SaveLine[] {
  return segments.map((save) => ({
    key: `${save.take}:${save.segment}`,
    text: `${capitalize(segmentLabel(save))}: ${segmentStatusText(save)}`,
    state: save.state,
    announce: `${capitalize(segmentLabel(save))}: ${SAVE_STATE_COPY[save.state]}`,
  }));
}
