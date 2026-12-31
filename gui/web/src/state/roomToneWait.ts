import { useSyncExternalStore } from "react";

/** Queued approvals the server refused with `room_tone_measuring`, by project key, then command. */
const waits = new Map<string, Map<string, readonly string[]>>();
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

/** Mark the command's edits as waiting, and ask `retry` to send it again after `retryAfterSec`. */
export function noteRoomToneWait(
  path: string,
  commandId: string,
  editIds: unknown,
  retryAfterSec: number | null,
  retry: () => void,
): void {
  const commands = waits.get(path) ?? new Map<string, readonly string[]>();
  commands.set(
    commandId,
    Array.isArray(editIds)
      ? editIds.filter((id) => typeof id === "string")
      : [],
  );
  waits.set(path, commands);
  publish(path);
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
