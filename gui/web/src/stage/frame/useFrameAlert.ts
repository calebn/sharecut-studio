import { createContext, useContext, useEffect, useId, useRef } from "react";
import type { AlertSlotItem } from "../../system/AlertSlot";

/** Lower numbers are more urgent. */
export const FRAME_ALERT_PRIORITY = {
  failed: 10,
  needsYou: 20,
  offer: 30,
} as const;

export type FrameAlert = Omit<AlertSlotItem, "id">;

type Entry = { priority: number; seq: number; item: AlertSlotItem };

function isPlainObject(value: unknown): value is Record<string, unknown> {
  if (typeof value !== "object" || value === null) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function shallowPlainEqual(
  a: Record<string, unknown>,
  b: Record<string, unknown>,
): boolean {
  if (Object.is(a, b)) return true;
  for (const key in a) {
    if (Object.hasOwn(a, key) && !Object.is(a[key], b[key])) return false;
  }
  for (const key in b) {
    if (
      Object.hasOwn(b, key) &&
      !Object.hasOwn(a, key) &&
      b[key] !== undefined
    ) {
      return false;
    }
  }
  return true;
}

function alertsEqual(a: AlertSlotItem, b: FrameAlert): boolean {
  const recA = a as Record<string, unknown>;
  const recB = b as Record<string, unknown>;
  for (const key in recA) {
    if (!Object.hasOwn(recA, key) || key === "id") continue;
    const va = recA[key];
    const vb = recB[key];
    if (Object.is(va, vb)) continue;
    if (isPlainObject(va) && isPlainObject(vb) && shallowPlainEqual(va, vb)) {
      continue;
    }
    return false;
  }
  for (const key in recB) {
    if (
      Object.hasOwn(recB, key) &&
      key !== "id" &&
      !Object.hasOwn(recA, key) &&
      recB[key] !== undefined
    ) {
      return false;
    }
  }
  return true;
}

export function createAlertStore() {
  const entries = new Map<string, Entry>();
  const listeners = new Set<() => void>();
  let snapshot: readonly AlertSlotItem[] = [];
  let seq = 0;
  return {
    set(id: string, priority: number, alert: FrameAlert | null) {
      if (alert) {
        const prev = entries.get(id);
        if (
          prev &&
          prev.priority === priority &&
          alertsEqual(prev.item, alert)
        ) {
          return;
        }
        entries.set(id, {
          priority,
          seq: prev?.seq ?? seq++,
          item: { ...alert, id },
        });
      } else if (!entries.delete(id)) return;
      snapshot = [...entries.values()]
        .sort((a, b) => a.priority - b.priority || b.seq - a.seq)
        .map((entry) => entry.item);
      for (const listener of listeners) listener();
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    getSnapshot: () => snapshot,
  };
}

export type FrameAlertEntry = FrameAlert & { id: string };

/** Divides a list index into a fraction below 1, so a list always sorts ahead of the numbered tiers. */
const FRAME_ALERT_LIST_SCALE = 1000;

export type AlertStore = ReturnType<typeof createAlertStore>;

export const AlertStoreContext = createContext<AlertStore | null>(null);

/**
 * Puts one alert in the frame's slot while `alert` is set. Alerts sort by
 * `priority`; the most urgent shows and the rest sit behind "+N".
 */
export function useFrameAlert(priority: number, alert: FrameAlert | null) {
  const store = useContext(AlertStoreContext);
  const id = useId();
  useEffect(() => {
    store?.set(id, priority, alert);
  });
  useEffect(() => () => store?.set(id, 0, null), [store, id]);
}

/**
 * Puts a list of alerts in the frame's slot, already ordered most urgent
 * first. They outrank every other frame alert, and drop out when the list
 * shrinks or the caller unmounts.
 */
export function useFrameAlertList(alerts: readonly FrameAlertEntry[]) {
  const store = useContext(AlertStoreContext);
  const base = useId();
  const held = useRef(new Set<string>());
  useEffect(() => {
    if (!store) return;
    const now = new Set<string>();
    alerts.forEach(({ id, ...alert }, index) => {
      const key = `${base}:${id}`;
      now.add(key);
      store.set(key, index / FRAME_ALERT_LIST_SCALE, alert);
    });
    for (const key of held.current) if (!now.has(key)) store.set(key, 0, null);
    held.current = now;
  });
  useEffect(
    () => () => {
      for (const key of held.current) store?.set(key, 0, null);
      held.current = new Set();
    },
    [store],
  );
}
