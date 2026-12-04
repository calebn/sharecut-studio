/**
 * Guarded `localStorage` access for per-browser conveniences.
 *
 * Reading or writing can throw (Safari private mode / blocked site data raise
 * `SecurityError`, full storage raises a quota error) and the global may be
 * missing entirely. Callers often run inside `useState` initializers, so these
 * helpers never throw: reads fall back to `null`, writes are dropped.
 */

export type LocalReadResult =
  | { ok: true; value: string | null }
  | { ok: false };

export function readLocalStatus(key: string): LocalReadResult {
  try {
    const storage = globalThis.localStorage;
    if (!storage) return { ok: false };
    return { ok: true, value: storage.getItem(key) };
  } catch {
    return { ok: false };
  }
}

export function readLocal(key: string): string | null {
  const result = readLocalStatus(key);
  return result.ok ? result.value : null;
}

export function writeLocal(key: string, value: string): boolean {
  try {
    const storage = globalThis.localStorage;
    if (!storage) return false;
    storage.setItem(key, value);
    return true;
  } catch {
    /* SecurityError / quota: preference just is not persisted */
    return false;
  }
}

export function removeLocal(key: string): void {
  try {
    globalThis.localStorage?.removeItem(key);
  } catch {
    /* SecurityError: nothing to clear */
  }
}

/** Whether a `storage` event is about this origin's localStorage (not sessionStorage). */
export function isLocalStorageEvent(event: StorageEvent): boolean {
  try {
    return event.storageArea === globalThis.localStorage;
  } catch {
    return false;
  }
}
