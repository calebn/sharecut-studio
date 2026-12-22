/**
 * How far the person moved the picture against the sound, kept in this browser for
 * each output: headphones over Bluetooth need another figure than the speakers.
 */

import { useSyncExternalStore } from "react";
import { outputRouteName, subscribeOutputRoute } from "../audio/outputRoute";
import { isLocalStorageEvent, readLocal, writeLocal } from "../utils/storage";

export const PICTURE_NUDGE_STORAGE_KEY = "sharecut:videoMonitor:pictureNudgeMs";
export const MAX_PICTURE_NUDGE_MS = 500;

const listeners = new Set<() => void>();

function readAll(raw: string | null): Record<string, unknown> {
  try {
    const parsed: unknown = JSON.parse(raw ?? "{}");
    return typeof parsed === "object" && parsed !== null ? { ...parsed } : {};
  } catch {
    return {};
  }
}

function clampNudge(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) return 0;
  return Math.max(
    -MAX_PICTURE_NUDGE_MS,
    Math.min(MAX_PICTURE_NUDGE_MS, Math.round(value)),
  );
}

let cache: {
  readonly raw: string | null;
  readonly all: Record<string, unknown>;
} | null = null;

/** The picture asks on every tick, so the text is only parsed again when it changed. */
function allNudges(): Record<string, unknown> {
  const raw = readLocal(PICTURE_NUDGE_STORAGE_KEY);
  if (cache?.raw !== raw) cache = { raw, all: readAll(raw) };
  return cache.all;
}

/** Milliseconds for the output in use; above 0 the picture comes earlier. */
export function pictureNudgeMs(): number {
  return clampNudge(allNudges()[outputRouteName()]);
}

export function setPictureNudgeMs(ms: number): void {
  const all = { ...allNudges(), [outputRouteName()]: clampNudge(ms) };
  // Where the browser refuses to keep it, it lasts until the page closes.
  writeLocal(PICTURE_NUDGE_STORAGE_KEY, JSON.stringify(all));
  cache = { raw: readLocal(PICTURE_NUDGE_STORAGE_KEY), all };
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  const leaveRoute = subscribeOutputRoute(listener);
  const onStorage = (event: StorageEvent) => {
    if (
      isLocalStorageEvent(event) &&
      (event.key === null || event.key === PICTURE_NUDGE_STORAGE_KEY)
    ) {
      listener();
    }
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    leaveRoute();
    window.removeEventListener("storage", onStorage);
  };
}

export function usePictureNudgeMs(): number {
  return useSyncExternalStore(subscribe, pictureNudgeMs, () => 0);
}
