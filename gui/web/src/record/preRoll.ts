import { loadHostRecordState } from "../api";
import { useDawStore } from "../state/dawStore";
import { ApiError, errorMessage } from "../utils/apiError";
import { roomToneRoundLeftMs } from "./hostControls";
import { prepareHostKeeperStorage } from "./hostKeeperStorage";
import { hostRecordsMic, someoneAccepted } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { submitHostRecordTransport } from "./hostTransport";
import {
  PRE_ROLL_ANNOUNCEMENT,
  PRE_ROLL_SKIP_GUARD_MS,
  preRollActive,
  preRollLeftMs,
} from "./preRollClock";
import {
  hasHardBlocker,
  MIC_OFF_NO_GUEST_REASON,
  nobodyRecordedReason,
  refusedAtCountdownCopy,
  startPromptFor,
  uncoveredPendingIds,
} from "./startPrompt";
import { isWaitingStart } from "./startRefusals";
import type { RecordSnapshot } from "./types";

/**
 * The host's "Quiet please": the first Record announces a 3 second countdown to the
 * room (`PreRoll`), and this tab sends the Start at its end. A tap while it runs is
 * "start now". The timer is a module handle, not a component effect, so a Stage
 * switch or an unmount does not lose the Start. Only the tab that announced the
 * countdown times it; a reloaded or second tab never starts a take on its own.
 */

const UNKNOWN_COMMAND = "unknown record command type";
const OFF_FOR_ROOM = "Quiet please is off";
const FIRST_TAKE_ONLY = "Quiet please only runs before the first take";

let timer: ReturnType<typeof setTimeout> | null = null;
let opening = false;
let visibilityBound = false;

/**
 * When the held countdown ends, by Start, a skip, a cancel or a snapshot that
 * closed it, its spoken line leaves the status region: a screen reader browsing
 * the page mid-take must not still read "Quiet please" (#6510 REC-04). A newer
 * line someone announced since is left alone.
 */
let lineClearBound = false;
function bindLineClear(): void {
  if (lineClearBound) return;
  lineClearBound = true;
  useRecordHostStore.subscribe((state, previous) => {
    if (previous.preRoll === null || state.preRoll !== null) return;
    if (useDawStore.getState().statusAnnouncement === PRE_ROLL_ANNOUNCEMENT)
      useDawStore.setState({ statusAnnouncement: "" });
  });
}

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

function countdownFailure(err: unknown): string {
  const live = useRecordHostStore.getState().snapshot;
  return isWaitingStart(err) && live
    ? refusedAtCountdownCopy(live)
    : errorMessage(err);
}

function startPayload(
  snapshot: RecordSnapshot | null,
  without: readonly string[],
): Record<string, unknown> {
  return snapshot
    ? { expected_take_index: snapshot.take_index, without: [...without] }
    : {};
}

function reopenStartPrompt(): boolean {
  const live = useRecordHostStore.getState().snapshot;
  if (!live || startPromptFor(live) === null) {
    return false;
  }
  useRecordHostStore.getState().setStartPromptOpen(true);
  return true;
}

/** Whether the first Record of this room should run the countdown. */
export function shouldPreRoll(
  snapshot: RecordSnapshot,
  elapsedSinceSnapshotMs: number,
  without: readonly string[] = [],
): boolean {
  return (
    snapshot.state === "lobby" &&
    !snapshot.takes?.length &&
    snapshot.pre_roll_enabled !== false &&
    !hasHardBlocker(snapshot) &&
    uncoveredPendingIds(snapshot, without).length === 0 &&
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
    if (useRecordHostStore.getState().snapshot?.state !== "recording") {
      useRecordHostStore.getState().setTransportError(countdownFailure(err));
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
  bindLineClear();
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
export async function recordOrSkipPreRoll({
  without = [],
}: {
  without?: readonly string[];
} = {}): Promise<void> {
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
      await submitHostRecordTransport("Start", startPayload(snapshot, without));
    } catch (err) {
      // Another surface started first: nothing to show. A guest who must join again ends the
      // count; any other refusal leaves the countdown and its timer, so the Start still comes.
      if (isWaitingStart(err)) {
        clearTimer();
        useRecordHostStore.getState().setPreRoll(null);
        if (useRecordHostStore.getState().snapshot?.state !== "recording") {
          useRecordHostStore
            .getState()
            .setTransportError(countdownFailure(err));
        }
      } else {
        throw err;
      }
    }
    if (useRecordHostStore.getState().snapshot?.state !== "lobby") {
      clearTimer();
      useRecordHostStore.getState().setPreRoll(null);
    }
    return;
  }
  if (opening || store.startPromptOpen) {
    return;
  }
  if (snapshot && !hasHardBlocker(snapshot)) {
    const nobody = nobodyRecordedReason(snapshot, store.micMissing);
    if (nobody) {
      throw new Error(nobody);
    }
    if (uncoveredPendingIds(snapshot, without).length > 0) {
      if (!someoneAccepted(snapshot)) {
        throw new Error(MIC_OFF_NO_GUEST_REASON);
      }
      store.setStartPromptOpen(true);
      return;
    }
  }
  store.setStartPromptOpen(false);
  if (!snapshot || !shouldPreRoll(snapshot, elapsed, without)) {
    await startOrPrompt(snapshot, without);
    return;
  }
  opening = true;
  try {
    // Keeper storage is ready by the time the Start goes out, so it never delays the first syllables.
    if (hostRecordsMic(snapshot)) {
      void prepareHostKeeperStorage().catch(() => undefined);
    }
    try {
      await submitHostRecordTransport("PreRoll", { without: [...without] });
    } catch (err) {
      if (isWaitingStart(err) && reopenStartPrompt()) {
        return;
      }
      if (refusedAsUnknown(err) || refusedAsOff(err)) {
        await startOrPrompt(snapshot, without);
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

async function startOrPrompt(
  snapshot: RecordSnapshot | null,
  without: readonly string[],
): Promise<void> {
  try {
    await submitHostRecordTransport("Start", startPayload(snapshot, without));
  } catch (err) {
    if (isWaitingStart(err) && reopenStartPrompt()) {
      return;
    }
    throw err;
  }
}
