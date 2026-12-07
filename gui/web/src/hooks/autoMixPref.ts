import { useSyncExternalStore } from "react";
import { isLocalStorageEvent, readLocal, writeLocal } from "../utils/storage";

/** Browser preference that pauses the automatic mix rebuild (`"off"`); the manual command still works. */
export const AUTO_MIX_PREF_KEY = "sharecut.autoMix";

const listeners = new Set<() => void>();

export function autoMixPaused(): boolean {
  return readLocal(AUTO_MIX_PREF_KEY) === "off";
}

/** Pause or resume the automatic rebuild in every part of this tab. */
export function setAutoMixPaused(paused: boolean): void {
  writeLocal(AUTO_MIX_PREF_KEY, paused ? "off" : "on");
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (
      isLocalStorageEvent(event) &&
      (event.key === null || event.key === AUTO_MIX_PREF_KEY)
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

/** Whether the automatic rebuild is paused, following changes from this or another tab. */
export function useAutoMixPaused(): boolean {
  return useSyncExternalStore(subscribe, autoMixPaused, () => false);
}
