import { PCM_WAV_HEADER_BYTES } from "../audio/wavHeader";
import type { KeeperMeta } from "./keeper/store";
import type { SegmentAckRow } from "./saveStatus";
import type { RecordSnapshot, TakeState } from "./types";

/** A stretch of audio on the take's active clock, pauses excluded. */
export type Span = { startMs: number; durationMs: number };

export type TakeCoverage =
  | { kind: "full"; takeMs: number; keptMs: number }
  | {
      kind: "partial";
      takeMs: number;
      keptMs: number;
      gaps: readonly Span[];
    }
  | { kind: "none"; takeMs: number };

/** A single hole this long is a lost mic. */
const GAP_MIN_MS = 1500;

/** Shorter holes are seams and rounding, unless a flapping mic leaves this much in all. */
const MISSING_TOTAL_MS = 3000;

const PCM_BYTES_PER_MS = 96;

export function takeLengthMs(
  take: TakeState,
  snapshot: RecordSnapshot,
): number {
  if (take.take_index === snapshot.take_index && snapshot.state !== "stopped") {
    return Math.max(0, snapshot.recording_ms ?? 0);
  }
  const end = take.stopped_wall_ms ?? null;
  if (end === null) {
    return 0;
  }
  const paused = take.pauses.reduce((sum, pause) => {
    const resumed = pause.resume_wall_ms ?? end;
    return sum + Math.max(0, resumed - pause.pause_wall_ms);
  }, 0);
  return Math.max(0, end - take.session_start_wall_ms - paused);
}

/**
 * Active take time before a participant consented. A guest who joins mid-take
 * is not expected to hold audio for it, so coverage starts here. The server
 * keeps one `consented_wall_ms` on the participant, overwrites it on every
 * consent and clears it on a rejoin, so it speaks for this take only when it
 * falls inside the take's window. Before the take began the consent predates
 * it and the whole lead-in is the guest's to hold (zero). After the take
 * stopped, or none, the lead-in cannot be attributed: infinity, which
 * `takeCoverage` clamps to the first held span.
 */
export function consentLeadMs(
  take: TakeState,
  consentedWallMs: number | null | undefined,
): number {
  if (consentedWallMs == null) {
    return Number.POSITIVE_INFINITY;
  }
  if (consentedWallMs < take.session_start_wall_ms) {
    return 0;
  }
  if (take.stopped_wall_ms != null && consentedWallMs > take.stopped_wall_ms) {
    return Number.POSITIVE_INFINITY;
  }
  const paused = take.pauses.reduce((sum, pause) => {
    const end = Math.min(
      pause.resume_wall_ms ?? consentedWallMs,
      consentedWallMs,
    );
    return sum + Math.max(0, end - pause.pause_wall_ms);
  }, 0);
  return Math.max(0, consentedWallMs - take.session_start_wall_ms - paused);
}

/**
 * `leadMs` of the take passed before the person was in it; the result covers
 * the rest. Audio held from before the consent proves they were in, so the lead
 * never runs past the first held span: a guest who taps Join again mid-take
 * after losing the mic still has that loss counted.
 */
export function takeCoverage(
  spans: readonly Span[],
  takeMs: number,
  leadMs = 0,
): TakeCoverage {
  const held = spans
    .filter((span) => span.durationMs > 0)
    .toSorted((a, b) => a.startMs - b.startMs);
  const lead =
    held.length === 0 && leadMs === Number.POSITIVE_INFINITY
      ? 0
      : Math.min(
          Math.max(0, leadMs),
          takeMs,
          Math.max(0, held[0]?.startMs ?? Number.POSITIVE_INFINITY),
        );
  if (held.length === 0) {
    return { kind: "none", takeMs: takeMs - lead };
  }
  const holes: Span[] = [];
  let cursor = lead;
  let keptMs = 0;
  for (const span of held) {
    if (span.startMs > cursor) {
      holes.push({ startMs: cursor, durationMs: span.startMs - cursor });
    }
    const end = Math.min(span.startMs + span.durationMs, takeMs);
    keptMs += Math.max(0, end - Math.max(cursor, span.startMs));
    cursor = Math.max(cursor, end);
  }
  if (takeMs > cursor) {
    holes.push({ startMs: cursor, durationMs: takeMs - cursor });
  }
  const gaps = holes.filter((hole) => hole.durationMs >= GAP_MIN_MS);
  const missingMs = holes.reduce((sum, hole) => sum + hole.durationMs, 0);
  if (gaps.length === 0 && missingMs < MISSING_TOTAL_MS) {
    return { kind: "full", takeMs: takeMs - lead, keptMs };
  }
  return {
    kind: "partial",
    takeMs: takeMs - lead,
    keptMs,
    gaps: gaps.length > 0 ? gaps : holes,
  };
}

/** Set only for a person whose every segment is saved but whose mic left a hole. */
export function partialCoverage(
  rows: readonly SegmentAckRow[],
  take: TakeState,
  snapshot: RecordSnapshot,
  consentedWallMs: number | null | undefined,
): { keptSec: number; takeSec: number } | null {
  const coverage = takeCoverage(
    spansFromRows(rows),
    takeLengthMs(take, snapshot),
    consentLeadMs(take, consentedWallMs),
  );
  return coverage.kind === "partial"
    ? {
        keptSec: Math.round(coverage.keptMs / 1000),
        takeSec: Math.round(coverage.takeMs / 1000),
      }
    : null;
}

/** True for rows that say the file holds no more than its header. A row with no size says nothing. */
export function rowsHoldNoAudio(rows: readonly SegmentAckRow[]): boolean {
  return (
    rows.length > 0 &&
    rows.every(
      (row) =>
        row.byte_length != null && row.byte_length <= PCM_WAV_HEADER_BYTES,
    )
  );
}

export function spansFromMetas(metas: readonly KeeperMeta[]): Span[] {
  return metas.map((meta) => ({
    startMs: meta.joinOffsetMs,
    durationMs: meta.samplesWritten / (meta.sampleRate / 1000),
  }));
}

export function spansFromRows(rows: readonly SegmentAckRow[]): Span[] {
  return rows.flatMap((row) =>
    row.byte_length == null
      ? []
      : [
          {
            startMs: row.join_offset_ms ?? 0,
            durationMs: Math.max(
              0,
              (row.byte_length - PCM_WAV_HEADER_BYTES) / PCM_BYTES_PER_MS,
            ),
          },
        ],
  );
}
