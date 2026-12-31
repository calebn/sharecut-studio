import { useSyncExternalStore } from "react";

/** Queued approvals the server refused with `room_tone_measuring`, by project key, then command. */
const waits = new Map<string, Map<string, readonly string[]>>();
type Landing = {
  promise: Promise<Record<string, unknown> | null>;
  settle: (data: Record<string, unknown> | null) => void;
};
const landings = new Map<string, Landing>();
const landingKey = (path: string, commandId: string) =>
  `${path}\u0000${commandId}`;
const snapshots = new Map<string, ReadonlySet<string>>();
const timers = new Map<string, number>();
const listeners = new Set<() => void>();
const NONE: ReadonlySet<string> = new Set();
const DEFAULT_RETRY_SEC = 2;

function publish(path: string): void {
  const ids = [...(waits.get(path)?.values() ?? [])].flat();
  if (ids.length) snapshots.set(path, new Set(ids));
  else snapshots.delete(path);
  for (const listener of [...listeners]) listener();
}

function landingOf(path: string, commandId: string): Landing["promise"] {
  const key = landingKey(path, commandId);
  let landing = landings.get(key);
  if (!landing) {
    let settle: Landing["settle"] = () => {};
    const promise = new Promise<Record<string, unknown> | null>((resolve) => {
      settle = resolve;
    });
    landing = { promise, settle };
    landings.set(key, landing);
  }
  return landing.promise;
}

/** The command applied (`data`) or was refused for good (null). */
export function settleRoomToneLanding(
  path: string,
  commandId: string,
  data: Record<string, unknown> | null,
): void {
  const key = landingKey(path, commandId);
  landings.get(key)?.settle(data);
  landings.delete(key);
}

/**
 * Mark the command's edits as waiting, and ask `retry` to send it again after `retryAfterSec`.
 * Resolves when the command lands or is refused.
 */
export function noteRoomToneWait(
  path: string,
  commandId: string,
  editIds: unknown,
  retryAfterSec: number | null,
  retry: () => void,
): Landing["promise"] {
  const commands = waits.get(path) ?? new Map<string, readonly string[]>();
  commands.set(
    commandId,
    Array.isArray(editIds)
      ? editIds.filter((id) => typeof id === "string")
      : [],
  );
  waits.set(path, commands);
  publish(path);
  if (!timers.has(path)) startTimer(path, retryAfterSec, retry);
  return landingOf(path, commandId);
}

function startTimer(
  path: string,
  retryAfterSec: number | null,
  retry: () => void,
): void {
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

export function endRoomToneWait(path: string, commandId: string): void {
  if (waits.get(path)?.delete(commandId)) publish(path);
}

/** The ids of this project's edits whose approval is waiting for room tone. */
export function roomToneWaitIds(path: string): ReadonlySet<string> {
  return snapshots.get(path) ?? NONE;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useRoomToneWaitIds(path: string): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, () => roomToneWaitIds(path));
}
