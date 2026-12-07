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

/** Shorter holes are segment seams and rounding, not a lost mic. */
export const GAP_MIN_MS = 1500;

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

export function takeCoverage(
  spans: readonly Span[],
  takeMs: number,
): TakeCoverage {
  const held = spans
    .filter((span) => span.durationMs > 0)
    .toSorted((a, b) => a.startMs - b.startMs);
  if (held.length === 0) {
    return { kind: "none", takeMs };
  }
  const gaps: Span[] = [];
  let cursor = 0;
  let keptMs = 0;
  for (const span of held) {
    if (span.startMs - cursor >= GAP_MIN_MS) {
      gaps.push({ startMs: cursor, durationMs: span.startMs - cursor });
    }
    const end = span.startMs + span.durationMs;
    keptMs += Math.max(0, end - Math.max(cursor, span.startMs));
    cursor = Math.max(cursor, end);
  }
  if (takeMs - cursor >= GAP_MIN_MS) {
    gaps.push({ startMs: cursor, durationMs: takeMs - cursor });
  }
  return gaps.length === 0
    ? { kind: "full", takeMs, keptMs }
    : { kind: "partial", takeMs, keptMs, gaps };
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
