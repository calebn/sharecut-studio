/**
 * Whether this browser plays cameras at 1080p (Settings › Video cache). Off by
 * default: the 540p files play everywhere and take a third of the space.
 */

import { useSyncExternalStore } from "react";
import { isLocalStorageEvent, readLocal, writeLocal } from "../utils/storage";

export const FULL_HD_PREVIEW_STORAGE_KEY = "sharecut:videoMonitor:1080p";

const listeners = new Set<() => void>();

function getSnapshot(): boolean {
  return readLocal(FULL_HD_PREVIEW_STORAGE_KEY) === "on";
}

export function setFullHdPreviews(on: boolean): void {
  writeLocal(FULL_HD_PREVIEW_STORAGE_KEY, on ? "on" : "off");
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (
      isLocalStorageEvent(event) &&
      (event.key === null || event.key === FULL_HD_PREVIEW_STORAGE_KEY)
    ) {
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useFullHdPreviews(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, () => false);
}
