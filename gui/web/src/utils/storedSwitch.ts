import { useSyncExternalStore } from "react";
import { isLocalStorageEvent, readLocal, writeLocal } from "./storage";

export type StoredSwitch = {
  readonly get: () => boolean;
  readonly set: (on: boolean) => void;
  /** Renders again when it changes, in this tab or another. */
  readonly use: () => boolean;
};

/** An on or off choice kept in this browser. */
export function createStoredSwitch(
  key: string,
  fallback: boolean,
): StoredSwitch {
  const listeners = new Set<() => void>();
  /** Where the browser keeps nothing, the choice lasts until the page closes. */
  let unsaved: boolean | null = null;
  const get = () => {
    if (unsaved !== null) return unsaved;
    const saved = readLocal(key);
    return saved === null ? fallback : saved === "on";
  };
  const set = (on: boolean) => {
    unsaved = writeLocal(key, on ? "on" : "off") ? null : on;
    for (const listener of [...listeners]) listener();
  };
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    const onStorage = (event: StorageEvent) => {
      if (
        isLocalStorageEvent(event) &&
        (event.key === null || event.key === key)
      ) {
        listener();
      }
    };
    window.addEventListener("storage", onStorage);
    return () => {
      listeners.delete(listener);
      window.removeEventListener("storage", onStorage);
    };
  };
  return {
    get,
    set,
    use: () => useSyncExternalStore(subscribe, get, () => fallback),
  };
}
