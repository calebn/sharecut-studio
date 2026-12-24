import { KEY_ID_MODULO, ROOM_KEY_BYTES } from "./frameCrypto";

/**
 * Hands the room key to each person without anyone in between reading it
 * (#6557, docs/record-sfu.md "Keys"). Each person's browser makes an ECDH P-256
 * key pair whose private half never leaves it, and sends the public half. The
 * host seals the room key to that public key: a fresh ephemeral key pair per
 * seal, ECDH, HKDF bound to the room, the person and the key id, then AES-GCM.
 * The online relay carries only public keys and sealed room keys.
 *
 * This keeps a listening relay out. It does not stop one that swaps the public
 * keys it carries; comparing a short code out of band would.
 */

const CURVE = { name: "ECDH", namedCurve: "P-256" } as const;
const SALT = new TextEncoder().encode("sharecut-room-key-wrap-v1");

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
};

/** Where a seal belongs; a seal made for another room, person or key id won't open. */
export type WrapContext = {
  readonly roomId: string;
  readonly participantId: string;
};

export async function generateExchangeKeys(): Promise<ExchangeKeys> {
  const pair = await crypto.subtle.generateKey(CURVE, false, ["deriveBits"]);
  const raw = await crypto.subtle.exportKey("raw", pair.publicKey);
  return {
    privateKey: pair.privateKey,
    publicKey: toB64u(new Uint8Array(raw)),
  };
}

/** The host seals `roomKey` (key id `keyId`) for the holder of `publicKey`. */
export async function wrapRoomKey(
  roomKey: Uint8Array,
  keyId: number,
  publicKey: string,
  ctx: WrapContext,
): Promise<WrappedRoomKey> {
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("a room key is 32 bytes");
  }
  checkKeyId(keyId);
  const recipient = await importPublic(publicKey);
  const ephemeral = await crypto.subtle.generateKey(CURVE, true, [
    "deriveBits",
  ]);
  const aes = await sealingKey(ephemeral.privateKey, recipient, keyId, ctx, [
    "encrypt",
  ]);
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const sealed = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv },
    aes,
    new Uint8Array(roomKey),
  );
  const ephemeralRaw = await crypto.subtle.exportKey(
    "raw",
    ephemeral.publicKey,
  );
  return {
    keyId,
    ephemeral: toB64u(new Uint8Array(ephemeralRaw)),
    iv: toB64u(iv),
    sealed: toB64u(new Uint8Array(sealed)),
  };
}

/** Opens a seal made for this browser; throws when it was made for anything else or changed. */
export async function unwrapRoomKey(
  wrapped: WrappedRoomKey,
  privateKey: CryptoKey,
  ctx: WrapContext,
): Promise<Uint8Array> {
  checkKeyId(wrapped.keyId);
  const ephemeral = await importPublic(wrapped.ephemeral);
  const aes = await sealingKey(privateKey, ephemeral, wrapped.keyId, ctx, [
    "decrypt",
  ]);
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

async function sealingKey(
  own: CryptoKey,
  other: CryptoKey,
  keyId: number,
  ctx: WrapContext,
  usages: KeyUsage[],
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
      salt: SALT,
      info: new TextEncoder().encode(
        JSON.stringify([ctx.roomId, ctx.participantId, keyId]),
      ),
    },
    shared,
    { name: "AES-GCM", length: 256 },
    false,
    usages,
  );
}

async function importPublic(b64u: string): Promise<CryptoKey> {
  return crypto.subtle.importKey("raw", fromB64u(b64u), CURVE, false, []);
}

function checkKeyId(id: number): void {
  if (!Number.isInteger(id) || id < 0 || id >= KEY_ID_MODULO) {
    throw new RangeError("a key id is a whole number from 0 to 255");
  }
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
