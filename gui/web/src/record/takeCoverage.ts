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

/**
 * Active take time before a participant consented. A guest who joins mid-take
 * is not expected to hold audio for it, so coverage starts here. The server
 * keeps `consented_wall_ms` on the participant; a consent before the take
 * began, or none, leaves nothing to subtract.
 */
export function consentLeadMs(
  take: TakeState,
  consentedWallMs: number | null | undefined,
): number {
  if (consentedWallMs == null) {
    return 0;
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

/** `leadMs` of the take passed before the person was in it; the result covers the rest. */
export function takeCoverage(
  spans: readonly Span[],
  takeMs: number,
  leadMs = 0,
): TakeCoverage {
  const lead = Math.min(Math.max(0, leadMs), takeMs);
  const held = spans
    .filter((span) => span.durationMs > 0)
    .toSorted((a, b) => a.startMs - b.startMs);
  if (held.length === 0) {
    return { kind: "none", takeMs: takeMs - lead };
  }
  const gaps: Span[] = [];
  let cursor = lead;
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
    ? { kind: "full", takeMs: takeMs - lead, keptMs }
    : { kind: "partial", takeMs: takeMs - lead, keptMs, gaps };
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
