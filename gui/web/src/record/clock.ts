import type { RecordSnapshot, TakeState } from "./types";

export function recordingClockMs(
  snap: RecordSnapshot,
  elapsedSinceSnapMs = 0,
): number {
  const base = snap.recording_ms ?? 0;
  if (snap.state !== "recording") {
    return base;
  }
  return base + Math.max(0, elapsedSinceSnapMs);
}

/**
 * The take's recording clock at `wallMs` of the room's wall clock: active time since
 * Start, pauses excluded. Mirrors the server's `recording_ms_at`.
 */
export function recordingMsAt(
  take: Pick<TakeState, "session_start_wall_ms" | "stopped_wall_ms" | "pauses">,
  wallMs: number,
): number {
  const end = take.stopped_wall_ms ?? wallMs;
  const clamped = Math.min(Math.max(wallMs, take.session_start_wall_ms), end);
  const paused = take.pauses.reduce((sum, pause) => {
    const resumed = pause.resume_wall_ms ?? clamped;
    return sum + Math.max(0, Math.min(resumed, clamped) - pause.pause_wall_ms);
  }, 0);
  return Math.max(0, clamped - take.session_start_wall_ms - paused);
}
