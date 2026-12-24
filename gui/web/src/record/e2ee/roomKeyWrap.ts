import { checkKeyId, ROOM_KEY_BYTES } from "./frameCrypto";

/**
 * Hands the room key to each person without anyone in between reading it or
 * slipping in a key of its own (#6557, docs/record-sfu.md "Keys").
 *
 * Each person's browser makes an ECDH P-256 key pair whose private half never
 * leaves it, and sends the public half. The host seals the room key to it: a
 * fresh ephemeral key pair per seal, ECDH, HKDF bound to the room, the person,
 * the key id and both public keys, then AES-GCM.
 *
 * Both directions are also authenticated with the link secret, which the
 * invite link carries in its fragment: browsers never send a fragment to a
 * server, so the online relay never learns it. The person proves their public
 * key with it, and the host proves each seal with it, so a relay can neither
 * swap a person's key nor hand them a room key of its own. Anyone holding the
 * link can join the room anyway, so the secret adds no one who couldn't.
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

/** A room key sealed for one person. Every field is base64url but `keyId`. */
export type WrappedRoomKey = {
  readonly keyId: number;
  readonly ephemeral: string;
  readonly iv: string;
  readonly sealed: string;
  /** The host's proof, made with the link secret. */
  readonly mac: string;
};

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

/** The host seals `roomKey` (key id `keyId`) for the holder of `publicKey`. */
export async function wrapRoomKey(
  roomKey: Uint8Array,
  keyId: number,
  publicKey: string,
  ctx: WrapContext,
  authKey: CryptoKey,
): Promise<WrappedRoomKey> {
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("a room key is 32 bytes");
  }
  checkKeyId(keyId);
  const recipient = await importPublic(publicKey);
  const ephemeral = await crypto.subtle.generateKey(CURVE, false, [
    "deriveBits",
  ]);
  const ephemeralB64 = toB64u(
    new Uint8Array(await crypto.subtle.exportKey("raw", ephemeral.publicKey)),
  );
  const aes = await sealingKey(ephemeral.privateKey, recipient, {
    keyId,
    ctx,
    ephemeral: ephemeralB64,
    recipient: publicKey,
    usages: ["encrypt"],
  });
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const sealed = toB64u(
    new Uint8Array(
      await crypto.subtle.encrypt(
        { name: "AES-GCM", iv },
        aes,
        new Uint8Array(roomKey),
      ),
    ),
  );
  const ivB64 = toB64u(iv);
  const mac = await sign(
    authKey,
    sealFields(ctx, keyId, ephemeralB64, publicKey, ivB64, sealed),
  );
  return { keyId, ephemeral: ephemeralB64, iv: ivB64, sealed, mac };
}

/**
 * Opens a seal made for this browser by the host; throws when the host's proof
 * fails, or the seal was made for anything else or changed.
 */
export async function unwrapRoomKey(
  wrapped: WrappedRoomKey,
  own: ExchangeKeys,
  ctx: WrapContext,
  authKey: CryptoKey,
): Promise<Uint8Array> {
  checkKeyId(wrapped.keyId);
  const proven = await verify(
    authKey,
    wrapped.mac,
    sealFields(
      ctx,
      wrapped.keyId,
      wrapped.ephemeral,
      own.publicKey,
      wrapped.iv,
      wrapped.sealed,
    ),
  );
  if (!proven) throw new Error("the room key was not sealed by the host");
  const ephemeral = await importPublic(wrapped.ephemeral);
  const aes = await sealingKey(own.privateKey, ephemeral, {
    keyId: wrapped.keyId,
    ctx,
    ephemeral: wrapped.ephemeral,
    recipient: own.publicKey,
    usages: ["decrypt"],
  });
  const plain = new Uint8Array(
    await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: fromB64u(wrapped.iv) },
      aes,
      fromB64u(wrapped.sealed),
    ),
  );
  if (plain.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("the sealed room key has the wrong size");
  }
  return plain;
}

function sealFields(
  ctx: WrapContext,
  keyId: number,
  ephemeral: string,
  recipient: string,
  iv: string,
  sealed: string,
): unknown[] {
  return [
    "host",
    ctx.roomId,
    ctx.participantId,
    keyId,
    ephemeral,
    recipient,
    iv,
    sealed,
  ];
}

async function sealingKey(
  own: CryptoKey,
  other: CryptoKey,
  p: {
    keyId: number;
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
          p.keyId,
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
  const mac = await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode(JSON.stringify(fields)),
  );
  return toB64u(new Uint8Array(mac));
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
  return crypto.subtle.verify(
    "HMAC",
    key,
    given,
    new TextEncoder().encode(JSON.stringify(fields)),
  );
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
