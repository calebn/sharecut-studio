/**
 * What this tab holds about queued approvals waiting for room tone: when to drain again, and who
 * awaits the outcome. Which edits are waiting is read from the offline queue itself.
 */
type Landing = {
  path: string;
  commandId: string;
  start?: (waiting: boolean) => void;
  promise: Promise<Record<string, unknown> | null>;
  settle: (data: Record<string, unknown> | null) => void;
};
const landings = new Map<string, Landing>();
const landingKey = (path: string, commandId: string) =>
  `${path}\u0000${commandId}`;
const timers = new Map<string, number>();
const DEFAULT_RETRY_SEC = 2;

/** Ask `retry` to drain again after `retryAfterSec`; one timer per project. */
export function retryRoomToneWait(
  path: string,
  retryAfterSec: number | null,
  retry: () => void,
): void {
  if (timers.has(path)) return;
  timers.set(
    path,
    window.setTimeout(
      () => {
        timers.delete(path);
        retry();
      },
      (retryAfterSec ?? DEFAULT_RETRY_SEC) * 1000,
    ),
  );
}

/** Drop the pending retry: what is queued goes out on the ordinary drains again. */
export function cancelRoomToneRetry(path: string): void {
  window.clearTimeout(timers.get(path));
  timers.delete(path);
}

function trackLanding(path: string, commandId: string): Landing {
  const key = landingKey(path, commandId);
  let landing = landings.get(key);
  if (!landing) {
    let settle: Landing["settle"] = () => {};
    const promise = new Promise<Record<string, unknown> | null>((resolve) => {
      settle = resolve;
    });
    landing = { path, commandId, promise, settle };
    landings.set(key, landing);
  }
  return landing;
}

export function watchQueuedApproval(path: string, commandId: string) {
  const pending = trackLanding(path, commandId);
  const whenMeasuring = new Promise<boolean>((resolve) => {
    pending.start = resolve;
  });
  return { whenMeasuring, landing: pending.promise };
}

export function noteRoomToneWait(path: string, commandId: string) {
  const pending = landings.get(landingKey(path, commandId));
  if (!pending?.start) return;
  pending.start(true);
  delete pending.start;
}

export function roomToneLanding(path: string, commandId: string) {
  const pending = trackLanding(path, commandId);
  noteRoomToneWait(path, commandId);
  return pending.promise;
}

export function settleRoomToneLanding(
  path: string,
  commandId: string,
  data: Record<string, unknown> | null,
): void {
  const key = landingKey(path, commandId);
  const pending = landings.get(key);
  pending?.start?.(false);
  pending?.settle(pending.start || data?.idempotent === true ? null : data);
  landings.delete(key);
}

/**
 * Take before reading the queue, then call with what was read: an awaited command that is gone
 * was sent or removed by someone else.
 */
export function departedLandings(
  path: string,
): (queue: readonly { command_id: string }[]) => void {
  const awaited = [...landings.values()].filter((l) => l.path === path);
  return (queue) => {
    for (const { commandId } of awaited)
      if (!queue.some((row) => row.command_id === commandId))
        settleRoomToneLanding(path, commandId, null);
  };
}
