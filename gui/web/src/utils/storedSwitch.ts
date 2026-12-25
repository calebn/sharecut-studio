import { useSyncExternalStore } from "react";
import { isLocalStorageEvent, readLocal, writeLocal } from "./storage";

type Stored<T> = {
  readonly get: () => T;
  readonly set: (value: T) => void;
  /** Renders again when it changes, in this tab or another. */
  readonly use: () => T;
};

export type StoredSwitch = Stored<boolean>;

/** A choice kept in this browser, the same everywhere in the page. */
export function createStoredChoice<T extends string | boolean>(
  key: string,
  read: (saved: string | null) => T,
  write: (value: T) => string,
): Stored<T> {
  const listeners = new Set<() => void>();
  /** Where the browser keeps nothing, the choice lasts until the page closes. */
  let unsaved: { readonly value: T } | null = null;
  const get = () => (unsaved ? unsaved.value : read(readLocal(key)));
  const set = (value: T) => {
    unsaved = writeLocal(key, write(value)) ? null : { value };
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
    use: () => useSyncExternalStore(subscribe, get, () => read(null)),
  };
}

/** An on or off choice kept in this browser. */
export function createStoredSwitch(
  key: string,
  fallback: boolean,
): StoredSwitch {
  return createStoredChoice(
    key,
    (saved) => (saved === null ? fallback : saved === "on"),
    (on) => (on ? "on" : "off"),
  );
}
