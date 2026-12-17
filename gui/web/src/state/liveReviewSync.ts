import { useSyncExternalStore } from "react";
import type { HostCause } from "./hostReach";

/** Live sync state shown to an unpinned live review guest on the Player. */
export type LiveSyncStatus = "synced" | "updating" | "offline";

export interface LiveReviewSyncSnapshot {
  readonly token: string | null;
  /** `null` until the socket opens once; `true` when open; `false` after a drop. */
  readonly wsConnected: boolean | null;
  /** True while `useProxyTransport` is fetching an updated manifest for this token. */
  readonly manifestUpdating: boolean;
  /** True while the browser reports `navigator.onLine === false`. */
  readonly deviceOffline: boolean;
}

const listeners = new Set<() => void>();

let currentToken: string | null = null;
let wsConnected: boolean | null = null;
let manifestUpdating = false;

function readDeviceOffline(): boolean {
  return typeof navigator !== "undefined" && navigator.onLine === false;
}

let snapshot: LiveReviewSyncSnapshot = {
  token: null,
  wsConnected: null,
  manifestUpdating: false,
  deviceOffline: readDeviceOffline(),
};

function publish(): void {
  const offline = readDeviceOffline();
  if (
    snapshot.token === currentToken &&
    snapshot.wsConnected === wsConnected &&
    snapshot.manifestUpdating === manifestUpdating &&
    snapshot.deviceOffline === offline
  ) {
    return;
  }
  snapshot = {
    token: currentToken,
    wsConnected,
    manifestUpdating,
    deviceOffline: offline,
  };
  for (const listener of [...listeners]) listener();
}

function adopt(token: string): void {
  if (currentToken === token) return;
  currentToken = token;
  wsConnected = null;
  manifestUpdating = false;
}

/** Record guest WebSocket liveness for `token` (`null` resets on unmount/scope switch). */
export function noteGuestWsState(
  token: string,
  connected: boolean | null,
): void {
  if (connected === null) {
    if (currentToken !== token) return;
    wsConnected = null;
    publish();
    return;
  }
  adopt(token);
  wsConnected = connected;
  publish();
}

/** Record whether `useProxyTransport` is fetching a fresh proxy manifest for `token`. */
export function noteGuestManifestUpdating(
  token: string,
  updating: boolean,
): void {
  if (!updating && currentToken !== token) return;
  adopt(token);
  manifestUpdating = updating;
  publish();
}

export function resetLiveReviewSync(): void {
  currentToken = null;
  wsConnected = null;
  manifestUpdating = false;
  publish();
}

function onBrowserLine(): void {
  publish();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0 && typeof window !== "undefined") {
    window.addEventListener("online", onBrowserLine);
    window.addEventListener("offline", onBrowserLine);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && typeof window !== "undefined") {
      window.removeEventListener("online", onBrowserLine);
      window.removeEventListener("offline", onBrowserLine);
    }
  };
}

const IDLE_SNAPSHOT: LiveReviewSyncSnapshot = {
  token: null,
  wsConnected: null,
  manifestUpdating: false,
  deviceOffline: false,
};

function getSnapshot(): LiveReviewSyncSnapshot {
  const offline = readDeviceOffline();
  if (snapshot.deviceOffline !== offline) {
    snapshot = { ...snapshot, deviceOffline: offline };
  }
  return snapshot;
}

export function useLiveReviewSync(
  forToken: string | null,
): LiveReviewSyncSnapshot {
  const current = useSyncExternalStore(
    subscribe,
    getSnapshot,
    () => IDLE_SNAPSHOT,
  );
  if (forToken === null) return IDLE_SNAPSHOT;
  if (current.token !== forToken) {
    return {
      token: forToken,
      wsConnected: null,
      manifestUpdating: false,
      deviceOffline: current.deviceOffline,
    };
  }
  return current;
}

export interface LiveSyncInputs {
  readonly guest: boolean;
  readonly frozenReview: boolean;
  readonly hasProject: boolean;
  readonly guestActive: boolean;
  readonly readsSavedCopy: boolean;
  readonly hostCause: HostCause | null;
  readonly sync: LiveReviewSyncSnapshot;
  readonly guestRebuilding: boolean;
  readonly mixBehind: boolean;
  readonly hasAudioError: boolean;
  readonly frameRecovery: boolean;
}

/**
 * Derive the live review sync indicator for unpinned live share guests.
 * Returns `undefined` for hosts and pinned/frozen links (`D-review-live-vs-pinned`).
 */
export function resolveLiveSyncStatus(
  input: LiveSyncInputs,
): LiveSyncStatus | undefined {
  if (
    !input.guest ||
    input.frozenReview ||
    !input.hasProject ||
    (!input.guestActive && !input.readsSavedCopy) ||
    input.hasAudioError ||
    input.frameRecovery
  ) {
    return undefined;
  }
  if (
    input.readsSavedCopy ||
    input.hostCause !== null ||
    input.sync.deviceOffline ||
    input.sync.wsConnected === false
  ) {
    return "offline";
  }
  if (input.guestRebuilding || input.sync.manifestUpdating) {
    return "updating";
  }
  if (input.mixBehind) {
    return undefined;
  }
  return "synced";
}
