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
 * Two host tabs opened at once could each make one; the one whose write
 * lost takes the kept set when it reads it back.
 */
export function hostRoomKeys(
  sessionId: string,
  store: KeyStore = idbStore,
): Promise<HostRoomKeys> {
  const have = loaded.get(store)?.get(sessionId);
  // A copy of the secret, so a caller that wipes its bytes can't wipe them for the next link.
  if (have) {
    return Promise.resolve({
      ...have,
      linkSecret: new Uint8Array(have.linkSecret),
    });
  }
  const held = pending.get(sessionId);
  if (held) return held;
  const loading = loadOrMake(sessionId, store);
  pending.set(sessionId, loading);
  void loading.then(
    (keys) => {
      pending.delete(sessionId);
      const mine = loaded.get(store) ?? new Map<string, HostRoomKeys>();
      const own = { ...keys, linkSecret: new Uint8Array(keys.linkSecret) };
      loaded.set(store, mine.set(sessionId, own));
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
  let readable = true;
  try {
    kept = await store.get(key);
  } catch {
    // Keys for this page only, and never written over ones that may be kept.
    readable = false;
  }
  if (isStored(kept)) return fromStored(kept);
  const identity = await generateHostIdentity();
  const linkSecret = newLinkSecret();
  const stored: Stored = {
    v: 1,
    signingKey: identity.signingKey,
    publicKey: identity.publicKey,
    linkSecret,
  };
  let persisted = false;
  if (readable) {
    try {
      await store.set(key, stored);
      const back = await store.get(key);
      // Another tab made this room's keys at the same moment and its write won: use those.
      if (isStored(back) && back.publicKey !== stored.publicKey) {
        return fromStored(back);
      }
      persisted = isStored(back);
    } catch {
      // Kept for this page only; links made now stop working after a reload.
    }
  }
  return {
    identity,
    fingerprint: await hostFingerprint(identity.publicKey),
    linkSecret,
    persisted,
  };
}

async function fromStored(kept: Stored): Promise<HostRoomKeys> {
  return {
    identity: { signingKey: kept.signingKey, publicKey: kept.publicKey },
    fingerprint: await hostFingerprint(kept.publicKey),
    linkSecret: new Uint8Array(kept.linkSecret),
    persisted: true,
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
