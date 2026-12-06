import { loadHostRecordState } from "../api";
import { useDawStore } from "../state/dawStore";
import { ApiError, errorMessage } from "../utils/apiError";
import { roomToneRoundLeftMs } from "./hostControls";
import { prepareHostKeeperStorage } from "./hostKeeperStorage";
import { hostRecordsMic } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { submitHostRecordTransport } from "./hostTransport";
import {
  PRE_ROLL_ANNOUNCEMENT,
  PRE_ROLL_SKIP_GUARD_MS,
  preRollActive,
  preRollLeftMs,
} from "./preRollClock";
import type { RecordSnapshot } from "./types";

/**
 * The host's "Quiet please": the first Record announces a 3 second countdown to the
 * room (`PreRoll`), and this tab sends the Start at its end. A tap while it runs is
 * "start now". The timer is a module handle, not a component effect, so a Stage
 * switch or an unmount does not lose the Start. Only the tab that announced the
 * countdown times it; a reloaded or second tab never starts a take on its own.
 */

const SUPERSEDED = "start superseded";
const UNKNOWN_COMMAND = "unknown record command type";
const OFF_FOR_ROOM = "Quiet please is off";
const FIRST_TAKE_ONLY = "Quiet please only runs before the first take";

let timer: ReturnType<typeof setTimeout> | null = null;
let opening = false;
let visibilityBound = false;

function clearTimer(): void {
  if (timer !== null) {
    clearTimeout(timer);
    timer = null;
  }
}

/** An older server refuses `PreRoll` as an unknown command: Record then starts at once. */
function refusedAsUnknown(err: unknown): boolean {
  return (
    (err instanceof ApiError && err.code === "invalid_record_request") ||
    (err instanceof Error && err.message.includes(UNKNOWN_COMMAND))
  );
}

/** This tab's snapshot was stale: the setting is off now, so Record starts at once. */
function refusedAsOff(err: unknown): boolean {
  return err instanceof Error && err.message.includes(OFF_FOR_ROOM);
}

/** Another surface started the first take while PreRoll was in flight. */
function refusedAsAfterFirstTake(err: unknown): boolean {
  return err instanceof Error && err.message.includes(FIRST_TAKE_ONLY);
}

async function startedElsewhereDuringPreRoll(
  err: unknown,
  sessionId: string,
): Promise<boolean> {
  if (!refusedAsAfterFirstTake(err)) {
    return false;
  }
  const live = useRecordHostStore.getState().snapshot;
  if (live?.session_id === sessionId && live.state === "recording") {
    return true;
  }
  const path = useDawStore.getState().projectPath;
  if (!path) {
    return false;
  }
  const current = await loadHostRecordState(path).catch(() => null);
  if (
    useDawStore.getState().projectPath === path &&
    current?.session_id === sessionId &&
    current.state === "recording"
  ) {
    useRecordHostStore.getState().setSnapshot(current);
    return true;
  }
  return false;
}

function superseded(err: unknown): boolean {
  return err instanceof Error && err.message.includes(SUPERSEDED);
}

/** Whether the first Record of this room should run the countdown. */
export function shouldPreRoll(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs: number,
): boolean {
  return (
    snapshot.state === "lobby" &&
    !snapshot.takes?.length &&
    snapshot.pre_roll_enabled !== false &&
    (snapshot.start_blockers ?? []).length === 0 &&
    roomToneRoundLeftMs(snapshot, elapsedSinceSnapshotMs) === 0 &&
    !preRollActive(snapshot, elapsedSinceSnapshotMs)
  );
}

async function fire(round: number): Promise<void> {
  timer = null;
  const store = useRecordHostStore.getState();
  const held = store.preRoll;
  const snapshot = store.snapshot;
  if (!held || held.round !== round) {
    return;
  }
  try {
    // Only the countdown this timer was armed for: a later round (another surface re-opened
    // it) or a closed one is not ours to end.
    if (
      !snapshot ||
      snapshot.state !== "lobby" ||
      snapshot.pre_roll?.round !== round
    ) {
      return;
    }
    await submitHostRecordTransport("Start", { expected_take_index: -1 });
  } catch (err) {
    // Another surface started first, or the take is already open: nothing to show.
    if (
      !superseded(err) &&
      useRecordHostStore.getState().snapshot?.state !== "recording"
    ) {
      useRecordHostStore.getState().setTransportError(errorMessage(err));
    }
  } finally {
    if (useRecordHostStore.getState().preRoll?.round === round) {
      useRecordHostStore.getState().setPreRoll(null);
    }
  }
}

function onVisible(): void {
  if (document.visibilityState !== "visible") {
    return;
  }
  const held = useRecordHostStore.getState().preRoll;
  if (held && timer !== null && performance.now() >= held.dueAtMs) {
    clearTimer();
    void fire(held.round);
  }
}

function arm(snapshot: RecordSnapshot, receivedAtMs: number): void {
  const round = snapshot.pre_roll?.round ?? 0;
  const left = snapshot.pre_roll_left_ms ?? preRollLeftMs(snapshot, 0) ?? 0;
  // The response left the server after the command applied, so this is never early.
  const dueAtMs = receivedAtMs + Math.max(0, left);
  clearTimer();
  useRecordHostStore.getState().setPreRoll({
    round,
    sessionId: snapshot.session_id,
    dueAtMs,
    armedAtMs: performance.now(),
  });
  timer = setTimeout(
    () => void fire(round),
    Math.max(0, dueAtMs - performance.now()),
  );
  if (!visibilityBound && typeof document !== "undefined") {
    visibilityBound = true;
    document.addEventListener("visibilitychange", onVisible);
  }
}

/** Cancel the held countdown's timer without a Start (tests and a room that ended). */
export function cancelPreRollTimer(): void {
  clearTimer();
  useRecordHostStore.getState().setPreRoll(null);
}

/**
 * The host's Record press. Runs the countdown on a first take, skips an open
 * one, and otherwise sends Start as before. It returns once the countdown is
 * announced; it never waits it out, so a second tap can skip it.
 */
export async function recordOrSkipPreRoll(): Promise<void> {
  const store = useRecordHostStore.getState();
  const snapshot = store.snapshot;
  const now = performance.now();
  const elapsed = store.receivedAtMs === null ? 0 : now - store.receivedAtMs;
  if (snapshot && preRollActive(snapshot, elapsed)) {
    // The end of a double-click on the idle face is not a request to skip.
    if (
      store.preRoll &&
      now - store.preRoll.armedAtMs < PRE_ROLL_SKIP_GUARD_MS
    ) {
      return;
    }
    try {
      await submitHostRecordTransport("Start", {
        expected_take_index: snapshot.take_index,
      });
    } catch (err) {
      // Another surface started first: the take is open, nothing to show. Any other
      // refusal leaves the countdown and its timer as they were, so the Start still comes.
      if (!superseded(err)) {
        throw err;
      }
    }
    if (useRecordHostStore.getState().snapshot?.state !== "lobby") {
      clearTimer();
      useRecordHostStore.getState().setPreRoll(null);
    }
    return;
  }
  if (opening) {
    return;
  }
  if (!snapshot || !shouldPreRoll(snapshot, elapsed)) {
    await submitHostRecordTransport("Start");
    return;
  }
  opening = true;
  try {
    // Keeper storage is ready by the time the Start goes out, so it never delays the first syllables.
    if (hostRecordsMic(snapshot)) {
      void prepareHostKeeperStorage().catch(() => undefined);
    }
    try {
      await submitHostRecordTransport("PreRoll");
    } catch (err) {
      if (refusedAsUnknown(err) || refusedAsOff(err)) {
        await submitHostRecordTransport("Start");
        return;
      }
      if (await startedElsewhereDuringPreRoll(err, snapshot.session_id)) {
        return;
      }
      throw err;
    }
    const after = useRecordHostStore.getState();
    if (after.snapshot?.pre_roll && after.receivedAtMs !== null) {
      arm(after.snapshot, after.receivedAtMs);
      // Spoken, never a toast: the toast covered the Record button and went stale at 2 and 1.
      useDawStore
        .getState()
        .announceStatus(PRE_ROLL_ANNOUNCEMENT, { toast: false });
    }
  } finally {
    opening = false;
  }
}
