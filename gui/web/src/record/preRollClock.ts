import { PRE_ROLL_MS, type RecordSnapshot } from "./types";

/** After the 1 the room shows "Quiet please" with no numeral for this long, then falls back to Waiting. */
export const PRE_ROLL_HOLD_MS = 1500;

/** A second tap inside this window of the countdown opening is the end of a double-click, not a skip. */
export const PRE_ROLL_SKIP_GUARD_MS = 500;

/** The one spoken line when the countdown opens, for every role. */
export const PRE_ROLL_ANNOUNCEMENT =
  "Quiet please. Recording starts in 3 seconds.";

/**
 * Milliseconds until the announced countdown ends: negative once it has ended,
 * null when none is announced. Measured on the server's clock (its own
 * `server_time_ns` against the round's due time) so a late or re-sent snapshot
 * never reopens an ended round; `pre_roll_left_ms` stands in when the
 * snapshot carries no server time.
 */
export function preRollLeftMs(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs = 0,
): number | null {
  const round = snapshot.pre_roll;
  if (!round) {
    return null;
  }
  const elapsed = Math.max(0, elapsedSinceSnapshotMs);
  if (snapshot.server_time_ns != null) {
    const dueMs = round.requested_wall_ms + round.duration_ms;
    return dueMs - snapshot.server_time_ns / 1e6 - elapsed;
  }
  return (snapshot.pre_roll_left_ms ?? 0) - elapsed;
}

/** The numeral the room reads while the countdown runs: 3, 2, 1. */
export function preRollNumeral(leftMs: number): 1 | 2 | 3 {
  return Math.min(3, Math.max(1, Math.ceil(leftMs / 1000))) as 1 | 2 | 3;
}

/** A countdown is open: announced and not yet at its end. */
export function preRollOpen(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs = 0,
): boolean {
  const left = preRollLeftMs(snapshot, elapsedSinceSnapshotMs);
  return snapshot.state === "lobby" && left !== null && left > 0;
}

/**
 * The countdown is open or in the hold after the 1: the room still reads "Quiet please"
 * and the host's Record still says "Start now", so a tap there is a skip, never a new count.
 */
export function preRollActive(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs = 0,
): boolean {
  const left = preRollLeftMs(snapshot, elapsedSinceSnapshotMs);
  return (
    snapshot.state === "lobby" && left !== null && left > -PRE_ROLL_HOLD_MS
  );
}

export { PRE_ROLL_MS };
