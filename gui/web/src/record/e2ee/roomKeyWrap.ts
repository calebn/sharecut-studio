import { checkEpoch, KEY_ID_MODULO, ROOM_KEY_BYTES } from "./frameCrypto";

/**
 * Hands the room key to each person so that nobody in between can read it, and
 * only the host can hand one out (#6557, docs/record-sfu.md "Keys").
 *
 * Each person's browser makes an ECDH P-256 key pair whose private half never
 * leaves it, and sends the public half. The host seals the room key to it: a
 * fresh ephemeral key pair per seal, ECDH, HKDF bound to the room, the person,
 * the epoch and both public keys, then AES-GCM.
 *
 * The invite link carries two things in its fragment, which browsers never send
 * to a server, so the online relay never learns them: the fingerprint of the
 * host's signing key, and a link secret.
 * - The host signs every seal (ECDSA P-256), and a person opens only a seal
 *   signed by the key the link names, so neither the relay nor anyone else
 *   holding the link can hand out a room key of their own.
 * - Each seal carries a rising epoch, signed and bound in, and a person refuses
 *   one older than the newest they hold, so an old seal can't roll the room key
 *   back.
 * - A person proves their public key with the link secret, which keeps a relay
 *   that doesn't hold the link from swapping it. Several guests share one link,
 *   so this can't tell guests apart: someone holding the link who also controls
 *   the relay could swap the key of a person as they join, and a guest who has
 *   left could stay in that way. Per-person links or a short code compared out
 *   of band would close that.
 */

const CURVE = { name: "ECDH", namedCurve: "P-256" } as const;
const WRAP_SALT = new TextEncoder().encode("sharecut-room-key-wrap-v2");
const AUTH_SALT = new TextEncoder().encode("sharecut-room-link-auth-v1");
export const LINK_SECRET_BYTES = 32;

export type ExchangeKeys = {
  /** Stays in this browser: not extractable. */
  readonly privateKey: CryptoKey;
  /** The uncompressed public point, base64url, to send to the host. */
  readonly publicKey: string;
};

/** The host's signing key, made once per room; the link names its fingerprint. */
export type HostIdentity = {
  /** Stays in the host's browser: not extractable. */
  readonly signingKey: CryptoKey;
  /** The uncompressed public point, base64url. */
  readonly publicKey: string;
};

/** A room key sealed for one person. The text fields are base64url. */
export type WrappedRoomKey = {
  /** Rises with every new room key; 0 to 2³² − 1. */
  readonly epoch: number;
  /** The id frames name this key by: `epoch` modulo 256. */
  readonly keyId: number;
  readonly ephemeral: string;
  readonly iv: string;
  readonly sealed: string;
  /** The host's public signing key; its fingerprint must match the link's. */
  readonly host: string;
  readonly signature: string;
};

/**
 * What a person checks a seal against: the link's host fingerprint, and the
 * newest room key they hold (its epoch and digest), which they keep.
 */
export type SealTrust = {
  readonly hostFingerprint: string;
  readonly latest: {
    readonly epoch: number;
    readonly keyDigest: string;
  } | null;
};

export type OpenedRoomKey = {
  readonly roomKey: Uint8Array;
  readonly epoch: number;
  readonly keyId: number;
  /** SHA-256 of the room key, base64url: two seals of one epoch must agree on it. */
  readonly keyDigest: string;
};

const SIGNING = { name: "ECDSA", namedCurve: "P-256" } as const;
const SIGNATURE = { name: "ECDSA", hash: "SHA-256" } as const;

export async function generateHostIdentity(): Promise<HostIdentity> {
  const pair = await crypto.subtle.generateKey(SIGNING, false, [
    "sign",
    "verify",
  ]);
  const raw = await crypto.subtle.exportKey("raw", pair.publicKey);
  return {
    signingKey: pair.privateKey,
    publicKey: toB64u(new Uint8Array(raw)),
  };
}

/** The SHA-256 of the host's public signing key, base64url, for the link's fragment. */
export async function hostFingerprint(publicKey: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", fromB64u(publicKey));
  return toB64u(new Uint8Array(digest));
}

/** Where a seal belongs; a seal made for another room, person or key id won't open. */
export type WrapContext = {
  readonly roomId: string;
  readonly participantId: string;
};

/** A fresh link secret, for the invite link's fragment. */
export function newLinkSecret(): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(LINK_SECRET_BYTES));
}

/** The key both sides prove their messages with, from the link secret. */
export async function linkAuthKey(linkSecret: Uint8Array): Promise<CryptoKey> {
  if (linkSecret.byteLength !== LINK_SECRET_BYTES) {
    throw new RangeError("a link secret is 32 bytes");
  }
  const base = await crypto.subtle.importKey(
    "raw",
    new Uint8Array(linkSecret),
    "HKDF",
    false,
    ["deriveKey"],
  );
  return crypto.subtle.deriveKey(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: AUTH_SALT,
      info: new TextEncoder().encode("hmac"),
    },
    base,
    { name: "HMAC", hash: "SHA-256", length: 256 },
    false,
    ["sign", "verify"],
  );
}

export async function generateExchangeKeys(): Promise<ExchangeKeys> {
  const pair = await crypto.subtle.generateKey(CURVE, false, ["deriveBits"]);
  const raw = await crypto.subtle.exportKey("raw", pair.publicKey);
  return {
    privateKey: pair.privateKey,
    publicKey: toB64u(new Uint8Array(raw)),
  };
}

/** A person's proof that `publicKey` is theirs, to send with it. */
export async function proveExchangeKey(
  publicKey: string,
  ctx: WrapContext,
  authKey: CryptoKey,
): Promise<string> {
  return sign(authKey, ["person", ctx.roomId, ctx.participantId, publicKey]);
}

/** Whether `publicKey` is a point on the curve a seal can be made for. */
export async function isExchangeKey(publicKey: string): Promise<boolean> {
  try {
    await importPublic(publicKey);
    return true;
  } catch {
    return false;
  }
}

/** The host checks a person's proof before sealing anything for that key. */
export async function verifyExchangeKey(
  publicKey: string,
  proof: string,
  ctx: WrapContext,
  authKey: CryptoKey,
): Promise<boolean> {
  return verify(authKey, proof, [
    "person",
    ctx.roomId,
    ctx.participantId,
    publicKey,
  ]);
}

/** The host seals `roomKey` (epoch `epoch`) for the holder of `publicKey`, and signs it. */
export async function wrapRoomKey(
  roomKey: Uint8Array,
  epoch: number,
  publicKey: string,
  ctx: WrapContext,
  host: HostIdentity,
): Promise<WrappedRoomKey> {
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("a room key is 32 bytes");
  }
  checkEpoch(epoch);
  const keyId = epoch % KEY_ID_MODULO;
  const recipient = await importPublic(publicKey);
  const ephemeral = await crypto.subtle.generateKey(CURVE, false, [
    "deriveBits",
  ]);
  const ephemeralB64 = toB64u(
    new Uint8Array(await crypto.subtle.exportKey("raw", ephemeral.publicKey)),
  );
  const aes = await sealingKey(ephemeral.privateKey, recipient, {
    epoch,
    ctx,
    ephemeral: ephemeralB64,
    recipient: publicKey,
    usages: ["encrypt"],
  });
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const plain = new Uint8Array(roomKey);
  let sealed: string;
  try {
    sealed = toB64u(
      new Uint8Array(
        await crypto.subtle.encrypt({ name: "AES-GCM", iv }, aes, plain),
      ),
    );
  } finally {
    plain.fill(0);
  }
  const ivB64 = toB64u(iv);
  const fields = sealFields(ctx, {
    epoch,
    ephemeral: ephemeralB64,
    recipient: publicKey,
    iv: ivB64,
    sealed,
    host: host.publicKey,
  });
  const signature = toB64u(
    new Uint8Array(
      await crypto.subtle.sign(SIGNATURE, host.signingKey, encode(fields)),
    ),
  );
  return {
    epoch,
    keyId,
    ephemeral: ephemeralB64,
    iv: ivB64,
    sealed,
    host: host.publicKey,
    signature,
  };
}

/**
 * Opens a seal made for this browser and signed by the host the link names;
 * throws when the signature, the epoch, the room, the person or any field is
 * not what it should be.
 */
export async function unwrapRoomKey(
  wrapped: WrappedRoomKey,
  own: ExchangeKeys,
  ctx: WrapContext,
  trust: SealTrust,
): Promise<OpenedRoomKey> {
  checkEpoch(wrapped.epoch);
  if (wrapped.keyId !== wrapped.epoch % KEY_ID_MODULO) {
    throw new RangeError("the key id doesn't match the epoch");
  }
  if (trust.latest !== null && wrapped.epoch < trust.latest.epoch) {
    throw new RangeError("an older room key than the one held");
  }
  if ((await hostFingerprint(wrapped.host)) !== trust.hostFingerprint) {
    throw new Error("the room key was not sealed by the host");
  }
  const hostKey = await crypto.subtle.importKey(
    "raw",
    fromB64u(wrapped.host),
    SIGNING,
    false,
    ["verify"],
  );
  const fields = sealFields(ctx, {
    epoch: wrapped.epoch,
    ephemeral: wrapped.ephemeral,
    recipient: own.publicKey,
    iv: wrapped.iv,
    sealed: wrapped.sealed,
    host: wrapped.host,
  });
  const signed = await crypto.subtle.verify(
    SIGNATURE,
    hostKey,
    fromB64u(wrapped.signature),
    encode(fields),
  );
  if (!signed) throw new Error("the room key was not sealed by the host");
  const ephemeral = await importPublic(wrapped.ephemeral);
  const aes = await sealingKey(own.privateKey, ephemeral, {
    epoch: wrapped.epoch,
    ctx,
    ephemeral: wrapped.ephemeral,
    recipient: own.publicKey,
    usages: ["decrypt"],
  });
  const roomKey = new Uint8Array(
    await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: fromB64u(wrapped.iv) },
      aes,
      fromB64u(wrapped.sealed),
    ),
  );
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("the sealed room key has the wrong size");
  }
  const keyDigest = toB64u(
    new Uint8Array(await crypto.subtle.digest("SHA-256", roomKey)),
  );
  // One epoch has one room key: a second, different one would split the room.
  if (
    trust.latest !== null &&
    wrapped.epoch === trust.latest.epoch &&
    keyDigest !== trust.latest.keyDigest
  ) {
    throw new Error("a different room key for an epoch already held");
  }
  return { roomKey, epoch: wrapped.epoch, keyId: wrapped.keyId, keyDigest };
}

function sealFields(
  ctx: WrapContext,
  f: {
    epoch: number;
    ephemeral: string;
    recipient: string;
    iv: string;
    sealed: string;
    host: string;
  },
): unknown[] {
  return [
    "host",
    ctx.roomId,
    ctx.participantId,
    f.epoch,
    f.ephemeral,
    f.recipient,
    f.iv,
    f.sealed,
    f.host,
  ];
}

async function sealingKey(
  own: CryptoKey,
  other: CryptoKey,
  p: {
    epoch: number;
    ctx: WrapContext;
    ephemeral: string;
    recipient: string;
    usages: KeyUsage[];
  },
): Promise<CryptoKey> {
  const bits = await crypto.subtle.deriveBits(
    { name: "ECDH", public: other },
    own,
    256,
  );
  const shared = await crypto.subtle.importKey("raw", bits, "HKDF", false, [
    "deriveKey",
  ]);
  return crypto.subtle.deriveKey(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: WRAP_SALT,
      // Both points, as HPKE binds them, so a seal can't be bent to another key.
      info: new TextEncoder().encode(
        JSON.stringify([
          p.ctx.roomId,
          p.ctx.participantId,
          p.epoch,
          p.ephemeral,
          p.recipient,
        ]),
      ),
    },
    shared,
    { name: "AES-GCM", length: 256 },
    false,
    p.usages,
  );
}

async function sign(key: CryptoKey, fields: unknown[]): Promise<string> {
  const mac = await crypto.subtle.sign("HMAC", key, encode(fields));
  return toB64u(new Uint8Array(mac));
}

function encode(fields: unknown[]): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(JSON.stringify(fields));
}

async function verify(
  key: CryptoKey,
  mac: string,
  fields: unknown[],
): Promise<boolean> {
  let given: Uint8Array<ArrayBuffer>;
  try {
    given = fromB64u(mac);
  } catch {
    return false;
  }
  return crypto.subtle.verify("HMAC", key, given, encode(fields));
}

async function importPublic(b64u: string): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", fromB64u(b64u), CURVE, false, []);
}

export function toB64u(data: Uint8Array): string {
  let text = "";
  for (const byte of data) text += String.fromCharCode(byte);
  return btoa(text)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}

export function fromB64u(text: string): Uint8Array<ArrayBuffer> {
  if (!/^[A-Za-z0-9_-]*$/.test(text)) throw new TypeError("not base64url");
  const padded = text.replaceAll("-", "+").replaceAll("_", "/");
  const raw = atob(padded + "=".repeat((4 - (padded.length % 4)) % 4));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}
