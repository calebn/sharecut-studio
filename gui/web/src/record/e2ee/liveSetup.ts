import { useEffect, useState } from "react";
import {
  type CantHearReason,
  LIVE_KEYS_TEMPORARY_COPY,
  LIVE_NO_LINK_KEYS_COPY,
  LIVE_NO_LINK_KEYS_LISTENER_COPY,
  LIVE_UNSUPPORTED_COPY,
  LIVE_UNSUPPORTED_HOST_COPY,
  LIVE_UNSUPPORTED_LISTENER_COPY,
} from "../../system/roomAlertModel";
import type { LiveE2eeSetup } from "../monitor/liveKeys";
import type { LiveMediaMode } from "../monitor/liveTransport";
import { hostRoomKeys } from "./hostRoomKeys";
import { detectE2eeMode } from "./liveE2ee";
import type { RoomLinkKeys } from "./roomLink";

/**
 * Whether live media through the media server is end-to-end encrypted
 * (#6557); on for every media server room (`MESH_E2EE_ON` is the same for
 * browser-to-browser rooms). The join sheet's Details
 * (`mediaServerLine`) says so, so the two change together.
 */
export const LIVE_E2EE_ON: boolean = true;

/**
 * Whether browser-to-browser rooms (up to 4) are end-to-end encrypted the
 * same way (`RecordMesh`'s `e2ee`, #6557). Once on, there is no fallback, as
 * through the media server: a browser that can't transform frames, or a link
 * without the room's keys, hears nothing live (it can still record), so the
 * relay has no plain path to force a room down to. On since #6557 slice 7,
 * part 2: the join sheet says so before Join and the host is told who can't
 * hear, and why.
 */
export const MESH_E2EE_ON: boolean = true;

/**
 * Whether this room's live media must be end-to-end encrypted: through the
 * media server while `on` (`LIVE_E2EE_ON`), browser to browser while `meshOn`
 * (`MESH_E2EE_ON`). Such a room never starts plain: a page without the keys,
 * or whose browser can't encrypt, hears nothing live (it can still record).
 */
export function liveE2eeApplies(
  liveMedia: LiveMediaMode,
  on: boolean = LIVE_E2EE_ON,
  meshOn: boolean = MESH_E2EE_ON,
): boolean {
  return liveMedia === "sfu" ? on : meshOn;
}

/**
 * Why this page can't hear an encrypted room: its link has no keys, or its
 * browser can't encrypt. Recording on the device carries on either way. Both
 * are known before Join; a refusal once in the room (`encrypt-failed`) is the
 * monitor's to find (`useRecordMonitor`'s `refused`).
 */
export type LiveE2eeLock = Exclude<CantHearReason, "encrypt-failed">;

/**
 * What the live room needs for encryption. `required` means the room's live
 * media must be encrypted (`liveE2eeApplies`); `blocked` means it must not
 * start, because this page has no keys for the room (yet) or can't use them.
 * `failed` is the host's: its keys couldn't be had (it tries again by itself).
 */
export type LiveE2eeState = {
  readonly setup: LiveE2eeSetup | null;
  readonly required: boolean;
  readonly blocked: boolean;
  readonly lock: LiveE2eeLock | null;
  readonly failed: boolean;
};

/** The host's monitor error when the room can't be heard for want of its keys. */
export const LIVE_E2EE_HOST_ERROR =
  "The room's encryption keys aren't available.";

/** How long the host waits before trying again for keys it couldn't have. */
export const HOST_KEYS_RETRY_MS = 10_000;

const OFF: LiveE2eeState = {
  setup: null,
  required: false,
  blocked: false,
  lock: null,
  failed: false,
};

function lockedBy(lock: LiveE2eeLock): LiveE2eeState {
  return { setup: null, required: true, blocked: true, lock, failed: false };
}

/** Whether this browser can encrypt live media at all. */
export function canEncryptLive(): boolean {
  return detectE2eeMode() !== "none";
}

/**
 * A guest's monitor with the reason it can't hear an encrypted room as its
 * error, which the room's alerts print as it is (no Retry: it wouldn't help).
 */
export function withLiveLock<T extends { error: string | null }>(
  monitor: T,
  lock: LiveE2eeLock | null,
  producer = false,
): T {
  if (!lock) return monitor;
  return { ...monitor, error: liveLockCopy(lock, producer) };
}

/** The sentence a page that can't hear an encrypted room prints. */
export function liveLockCopy(lock: LiveE2eeLock, producer = false): string {
  if (lock === "no-link-keys") {
    return producer ? LIVE_NO_LINK_KEYS_LISTENER_COPY : LIVE_NO_LINK_KEYS_COPY;
  }
  return producer ? LIVE_UNSUPPORTED_LISTENER_COPY : LIVE_UNSUPPORTED_COPY;
}

/**
 * The host's monitor error for the room's encryption, ahead of or after the
 * monitor's own: an app or browser that can't encrypt says so (no Retry);
 * keys that couldn't be had (tried again by itself) read as the room not
 * heard; keys that last only until a reload say to send the links again.
 */
export function hostLiveError(
  state: LiveE2eeState,
  monitorError: string | null,
): string | null {
  if (state.lock) return LIVE_UNSUPPORTED_HOST_COPY;
  if (monitorError) return monitorError;
  if (state.failed) return LIVE_E2EE_HOST_ERROR;
  const keys = state.setup?.role === "host" ? state.setup.keys : null;
  return keys && !keys.persisted ? LIVE_KEYS_TEMPORARY_COPY : null;
}

/** A string that changes whenever the setup does, so the live room starts again. */
export function liveE2eeKey(setup: LiveE2eeSetup | null | undefined): string {
  if (!setup) return "";
  return setup.role === "host"
    ? `host:${setup.roomId}:${setup.keys.fingerprint}`
    : `person:${setup.roomId}:${setup.hostFingerprint}`;
}

/** The host's setup: the keys kept for the room, the same ones its links carry. */
export function useHostLiveE2ee(
  sessionId: string | null,
  liveMedia: LiveMediaMode,
  on: boolean = LIVE_E2EE_ON,
  meshOn: boolean = MESH_E2EE_ON,
): LiveE2eeState {
  const required = liveE2eeApplies(liveMedia, on, meshOn);
  const supported = required && canEncryptLive();
  const room = supported ? sessionId : null;
  const [setup, setSetup] = useState<LiveE2eeSetup | null>(null);
  const [failedRoom, setFailedRoom] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!room) return;
    let current = true;
    let again: ReturnType<typeof setTimeout> | undefined;
    hostRoomKeys(room).then(
      (keys) => {
        if (!current) return;
        setSetup({ role: "host", roomId: room, keys });
        setFailedRoom(null);
      },
      () => {
        // No keys: the room stays blocked rather than sending plain media,
        // and tries again in a while.
        if (!current) return;
        setFailedRoom(room);
        again = setTimeout(() => setAttempt((n) => n + 1), HOST_KEYS_RETRY_MS);
      },
    );
    return () => {
      current = false;
      clearTimeout(again);
    };
  }, [room, attempt]);
  if (!required) return OFF;
  if (!supported) return lockedBy("unsupported");
  const mine = setup?.roomId === room ? setup : null;
  return {
    setup: mine,
    required: true,
    blocked: mine === null,
    lock: null,
    failed: mine === null && room !== null && failedRoom === room,
  };
}

/** A guest's or producer's setup: the keys in the link they opened. */
export function personLiveE2ee(
  sessionId: string | null,
  liveMedia: LiveMediaMode,
  linkKeys: RoomLinkKeys | null,
  on: boolean = LIVE_E2EE_ON,
  meshOn: boolean = MESH_E2EE_ON,
): LiveE2eeState {
  if (!liveE2eeApplies(liveMedia, on, meshOn)) return OFF;
  // The link first: a new browser wouldn't help a link without keys.
  if (!linkKeys) return lockedBy("no-link-keys");
  if (!canEncryptLive()) return lockedBy("unsupported");
  if (!sessionId) {
    return {
      setup: null,
      required: true,
      blocked: true,
      lock: null,
      failed: false,
    };
  }
  return {
    setup: {
      role: "person",
      roomId: sessionId,
      hostFingerprint: linkKeys.hostFingerprint,
      linkSecret: linkKeys.linkSecret,
    },
    required: true,
    blocked: false,
    lock: null,
    failed: false,
  };
}
