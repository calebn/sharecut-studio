import { idbGet, idbSet } from "../../state/idbKv";
import { MAX_EPOCH } from "./frameCrypto";
import {
  generateHostIdentity,
  type HostIdentity,
  hostFingerprint,
  LINK_SECRET_BYTES,
  newLinkSecret,
} from "./roomKeyWrap";

/**
 * The host's signing key and link secret for one room (#6557), kept in this
 * browser so that a reload doesn't break the links already sent: the links name
 * the key's fingerprint and carry the secret. The signing key stays not
 * extractable; IndexedDB keeps it as a key, never as bytes.
 *
 * Room key epochs start from the clock, in seconds since 2026, so a reloaded
 * host starts above any epoch it reached before (it rotates at most every two
 * seconds) without keeping a counter. A clock set back could start lower, and
 * people would then refuse the host's seals until it is right again.
 */

export type HostRoomKeys = {
  readonly identity: HostIdentity;
  readonly fingerprint: string;
  readonly linkSecret: Uint8Array;
  /** False when this browser couldn't keep them: links stop working after a reload. */
  readonly persisted: boolean;
};

type Stored = {
  v: 1;
  signingKey: CryptoKey;
  publicKey: string;
  linkSecret: Uint8Array;
};

export type KeyStore = {
  get(key: string): Promise<unknown>;
  set(key: string, value: unknown): Promise<void>;
};

const idbStore: KeyStore = { get: idbGet, set: idbSet };
const EPOCH_ORIGIN_MS = Date.UTC(2026, 0, 1);

const pending = new Map<string, Promise<HostRoomKeys>>();
/**
 * Keys this page already has, per store, so every link it makes for a room
 * carries the same ones even where the browser can't keep them.
 */
const loaded = new WeakMap<KeyStore, Map<string, HostRoomKeys>>();

/**
 * This room's keys: the ones kept for it, or new ones kept from now on. One
 * load per room at a time in this page, so two callers never make two sets.
 * Two host tabs opened at once could still each make one; the later write wins.
 */
export function hostRoomKeys(
  sessionId: string,
  store: KeyStore = idbStore,
): Promise<HostRoomKeys> {
  const have = loaded.get(store)?.get(sessionId);
  if (have) return Promise.resolve(have);
  const held = pending.get(sessionId);
  if (held) return held;
  const loading = loadOrMake(sessionId, store);
  pending.set(sessionId, loading);
  void loading.then(
    (keys) => {
      pending.delete(sessionId);
      const mine = loaded.get(store) ?? new Map<string, HostRoomKeys>();
      loaded.set(store, mine.set(sessionId, keys));
    },
    () => pending.delete(sessionId),
  );
  return loading;
}

async function loadOrMake(
  sessionId: string,
  store: KeyStore,
): Promise<HostRoomKeys> {
  const key = `live-e2ee:${sessionId}`;
  let kept: unknown;
  try {
    kept = await store.get(key);
  } catch {
    kept = undefined; // no database: keys for this page only
  }
  if (isStored(kept)) {
    const identity = { signingKey: kept.signingKey, publicKey: kept.publicKey };
    return {
      identity,
      fingerprint: await hostFingerprint(kept.publicKey),
      linkSecret: new Uint8Array(kept.linkSecret),
      persisted: true,
    };
  }
  const identity = await generateHostIdentity();
  const linkSecret = newLinkSecret();
  const stored: Stored = {
    v: 1,
    signingKey: identity.signingKey,
    publicKey: identity.publicKey,
    linkSecret,
  };
  let persisted = false;
  try {
    await store.set(key, stored);
    persisted = isStored(await store.get(key));
  } catch {
    // Kept for this page only; links made now stop working after a reload.
  }
  return {
    identity,
    fingerprint: await hostFingerprint(identity.publicKey),
    linkSecret,
    persisted,
  };
}

/** The first epoch for a host starting now. */
export function epochNow(nowMs: number = Date.now()): number {
  const seconds = Math.floor((nowMs - EPOCH_ORIGIN_MS) / 1000);
  return Math.min(MAX_EPOCH, Math.max(1, seconds));
}

function isStored(v: unknown): v is Stored {
  if (typeof v !== "object" || v === null) return false;
  const s = v as Partial<Stored>;
  return (
    s.v === 1 &&
    typeof s.publicKey === "string" &&
    typeof CryptoKey !== "undefined" &&
    s.signingKey instanceof CryptoKey &&
    s.linkSecret instanceof Uint8Array &&
    s.linkSecret.byteLength === LINK_SECRET_BYTES
  );
}
