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

/** A recording that began as a pause ended may read a hair before it. */
const ROUNDING_MS = 10;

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

/** The take's recording clock at `wallMs`: active time since Start, pauses excluded. */
function activeMsAt(take: TakeState, wallMs: number): number {
  const end = take.stopped_wall_ms ?? wallMs;
  const clamped = Math.min(Math.max(wallMs, take.session_start_wall_ms), end);
  const paused = take.pauses.reduce((sum, pause) => {
    const resumed = pause.resume_wall_ms ?? clamped;
    return sum + Math.max(0, Math.min(resumed, clamped) - pause.pause_wall_ms);
  }, 0);
  return Math.max(0, clamped - take.session_start_wall_ms - paused);
}

/**
 * How much the room asked for of a recording that began at `startMs` of the take's
 * clock and is `lengthMs` long. A page that hears late of a pause, of Stop or that
 * the person is not recorded any more goes on after it. One that missed a whole pause
 * keeps it, as landing does (`on_record_spans`).
 */
export function askedForMs(
  take: TakeState,
  participantId: string,
  startMs: number,
  lengthMs: number,
): number {
  const over =
    take.consent_windows?.[participantId]?.at(-1)?.end_wall_ms ??
    take.stopped_wall_ms ??
    Number.POSITIVE_INFINITY;
  let clockMs = startMs;
  let atMs = 0;
  let pausedAtMs = 0;
  for (const pause of take.pauses) {
    const pauseMs = activeMsAt(take, pause.pause_wall_ms);
    if (pauseMs <= startMs + ROUNDING_MS) continue;
    if (pause.pause_wall_ms >= over) break;
    const pausedAt = atMs + pauseMs - clockMs;
    if (pausedAt >= lengthMs) return lengthMs;
    const resumed = pause.resume_wall_ms ?? Number.POSITIVE_INFINITY;
    atMs = pausedAt + resumed - pause.pause_wall_ms;
    if (atMs >= lengthMs) return pausedAt;
    pausedAtMs = pausedAt;
    clockMs = pauseMs;
  }
  if (over === Number.POSITIVE_INFINITY) return lengthMs;
  const leftMs = activeMsAt(take, over) - clockMs;
  return leftMs > 0 ? Math.min(lengthMs, atMs + leftMs) : pausedAtMs;
}

/** When a person was in a take: the active time before they were, and the spans they had declined. */
export type ConsentBounds = { leadMs: number; declined: readonly Span[] };

/**
 * Reads the take's own consent windows for `participantId`: the lead runs to the
 * first window, and each Decline is excused until the next Accept (or the stop).
 * A take with no windows (stored before the server kept them) falls back to the
 * participant's single consent time, with nothing declined. Mirrors the server's
 * `take_consent_bounds`.
 */
export function consentBounds(
  take: TakeState,
  participantId: string,
  consentedWallMs: number | null | undefined,
): ConsentBounds {
  const windows = take.consent_windows?.[participantId] ?? [];
  const first = windows[0];
  if (!first) {
    return { leadMs: consentLeadMs(take, consentedWallMs), declined: [] };
  }
  const declined: Span[] = [];
  windows.forEach((window, index) => {
    if (window.end_wall_ms == null) {
      return;
    }
    const startMs = activeMsAt(take, window.end_wall_ms);
    const next = windows[index + 1];
    const endWall = next ? next.start_wall_ms : take.stopped_wall_ms;
    if (endWall == null) {
      return;
    }
    const endMs = activeMsAt(take, endWall);
    if (endMs > startMs) {
      declined.push({ startMs, durationMs: endMs - startMs });
    }
  });
  return {
    leadMs: activeMsAt(take, first.start_wall_ms),
    declined,
  };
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
 * after losing the mic still has that loss counted. `declined` spans (a Decline
 * until the next Accept) owe no audio either: they are neither holes nor part
 * of the take the person owes.
 */
export function takeCoverage(
  spans: readonly Span[],
  takeMs: number,
  leadMs = 0,
  declined: readonly Span[] = [],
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
  const excused = declined
    .filter((span) => span.durationMs > 0)
    .toSorted((a, b) => a.startMs - b.startMs);
  let excusedMs = 0;
  let excusedTo = lead;
  for (const span of excused) {
    const start = Math.max(span.startMs, excusedTo);
    const end = Math.min(span.startMs + span.durationMs, takeMs);
    excusedMs += Math.max(0, end - start);
    excusedTo = Math.max(excusedTo, end);
  }
  const owedMs = Math.max(0, takeMs - lead - excusedMs);
  if (held.length === 0) {
    return { kind: "none", takeMs: owedMs };
  }
  const covered = [
    ...held.map((span) => ({ ...span, kept: true })),
    ...excused.map((span) => ({ ...span, kept: false })),
  ].toSorted((a, b) => a.startMs - b.startMs);
  const holes: Span[] = [];
  let cursor = lead;
  let keptMs = 0;
  for (const span of covered) {
    if (span.startMs > cursor) {
      holes.push({ startMs: cursor, durationMs: span.startMs - cursor });
    }
    const end = Math.min(span.startMs + span.durationMs, takeMs);
    if (span.kept) {
      const from = Math.max(cursor, span.startMs);
      keptMs += Math.max(0, end - from) - excusedWithin(excused, from, end);
    }
    cursor = Math.max(cursor, end);
  }
  if (takeMs > cursor) {
    holes.push({ startMs: cursor, durationMs: takeMs - cursor });
  }
  const gaps = holes.filter((hole) => hole.durationMs >= GAP_MIN_MS);
  const missingMs = holes.reduce((sum, hole) => sum + hole.durationMs, 0);
  // Excused spans are not merged, so an overlap could count twice; never read more than owed.
  const keptOwedMs = Math.min(keptMs, owedMs);
  if (gaps.length === 0 && missingMs < MISSING_TOTAL_MS) {
    return { kind: "full", takeMs: owedMs, keptMs: keptOwedMs };
  }
  return {
    kind: "partial",
    takeMs: owedMs,
    keptMs: keptOwedMs,
    gaps: gaps.length > 0 ? gaps : holes,
  };
}

/** How much of `from`..`to` falls inside the (non-overlapping) excused spans. */
function excusedWithin(
  excused: readonly Span[],
  from: number,
  to: number,
): number {
  return excused.reduce((sum, span) => {
    const start = Math.max(span.startMs, from);
    const end = Math.min(span.startMs + span.durationMs, to);
    return sum + Math.max(0, end - start);
  }, 0);
}

/** Set only for a person whose every segment is saved but whose mic left a hole. */
export function partialCoverage(
  rows: readonly SegmentAckRow[],
  take: TakeState,
  snapshot: RecordSnapshot,
  participantId: string,
): { keptSec: number; takeSec: number } | null {
  const { leadMs, declined } = consentBounds(
    take,
    participantId,
    snapshot.participants.find(
      (person) => person.participant_id === participantId,
    )?.consented_wall_ms,
  );
  const coverage = takeCoverage(
    spansFromRows(rows),
    takeLengthMs(take, snapshot),
    leadMs,
    declined,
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
