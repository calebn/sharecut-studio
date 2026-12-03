/**
 * Whether this viewer sees other people's pointers (Settings › Show other
 * people's pointers). On by default, kept per browser like the theme. Off hides
 * every remote pointer, over the lanes and over controls; playheads, their
 * flags and selections stay, and this viewer's own pointer is still shared.
 */

import { useSyncExternalStore } from "react";
import { readLocal, writeLocal } from "../utils/storage";

export const SHOW_POINTERS_STORAGE_KEY = "daw_show_presence_pointers";

let current: boolean | null = null;
const listeners = new Set<() => void>();

function getSnapshot(): boolean {
  current ??= readLocal(SHOW_POINTERS_STORAGE_KEY) !== "off";
  return current;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function setShowOthersPointers(show: boolean): void {
  current = show;
  writeLocal(SHOW_POINTERS_STORAGE_KEY, show ? "on" : "off");
  for (const listener of [...listeners]) listener();
}

export function useShowOthersPointers(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, () => true);
}

/** Test seam: forget the cached value so the next read comes from storage. */
export function resetShowOthersPointersForTests(): void {
  current = null;
}
