/**
 * End-to-end encryption of the live room through the media server (#6557,
 * docs/record-sfu.md "Privacy"). Each encoded frame is encrypted in the
 * browser before it leaves and decrypted after it arrives, so the media server
 * forwards frames it cannot read.
 *
 * The room shares one secret, the room key. Each person encrypts under their
 * own key derived from it (HKDF with their participant id), so two people's
 * frames never share a key and a frame names its sender's key by its key id.
 * A frame keeps its first bytes readable (the VP8 header, the Opus table of
 * contents), as Jitsi and LiveKit do, so the media server can still find key
 * frames and switch simulcast layers; those bytes are authenticated, not
 * hidden. The rest is AES-GCM with a 12-byte IV, and a trailer carries the IV,
 * how many bytes were left readable and the key id:
 *
 *   [readable prefix][ciphertext + 16-byte tag][IV (12)][prefix length (1)][key id (1)]
 */

export const ROOM_KEY_BYTES = 32;
const IV_BYTES = 12;
const TAG_BYTES = 16;
const TRAILER_BYTES = IV_BYTES + 2;
/** Key ids wrap at a byte; a rotation keeps the last few, so a wrap never collides. */
export const KEY_ID_MODULO = 256;
const HKDF_SALT = new TextEncoder().encode("sharecut-live-e2ee-v1");

export type FrameKind = "audio" | "video-key" | "video-delta";

/**
 * Bytes left readable: a VP8 key frame's 10-byte header (frame tag, start
 * code, size), a delta frame's 3-byte frame tag, an Opus packet's TOC byte.
 */
export function readablePrefixBytes(kind: FrameKind): number {
  if (kind === "video-key") return 10;
  if (kind === "video-delta") return 3;
  return 1;
}

/** A fresh room key from the browser's random source. */
export function newRoomKey(): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(ROOM_KEY_BYTES));
}

/** `senderId`'s AES-GCM key for room key `keyId`. */
export async function senderKey(
  roomKey: Uint8Array,
  senderId: string,
  keyId: number,
): Promise<CryptoKey> {
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("a room key is 32 bytes");
  }
  checkKeyId(keyId);
  const base = await crypto.subtle.importKey(
    "raw",
    bytes(roomKey),
    "HKDF",
    false,
    ["deriveKey"],
  );
  return crypto.subtle.deriveKey(
    {
      name: "HKDF",
      hash: "SHA-256",
      salt: HKDF_SALT,
      info: new TextEncoder().encode(`${String(keyId)}:${senderId}`),
    },
    base,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

/**
 * Encrypts one person's outgoing frames. The IV is 4 random bytes for this
 * encryptor and an 8-byte frame counter, so it never repeats under one key,
 * even when a reloaded page takes up the same key again.
 */
export class FrameEncryptor {
  private readonly salt = crypto.getRandomValues(new Uint8Array(4));
  private counter = 0n;
  private key: { id: number; key: CryptoKey } | null = null;

  /** The key frames go out under from now on; `null` stops encrypting. */
  setKey(next: { id: number; key: CryptoKey } | null): void {
    if (next) checkKeyId(next.id);
    this.key = next;
  }

  get keyId(): number | null {
    return this.key?.id ?? null;
  }

  /** The frame as it goes on the wire, or `null` with no key yet (send nothing). */
  async encrypt(
    frame: ArrayBuffer,
    kind: FrameKind,
  ): Promise<ArrayBuffer | null> {
    const held = this.key;
    if (!held) return null;
    const plain = new Uint8Array(frame);
    const prefix = Math.min(readablePrefixBytes(kind), plain.byteLength);
    const iv = this.nextIv();
    const sealed = new Uint8Array(
      await crypto.subtle.encrypt(
        {
          name: "AES-GCM",
          iv: bytes(iv),
          additionalData: bytes(plain.subarray(0, prefix)),
          tagLength: TAG_BYTES * 8,
        },
        held.key,
        bytes(plain.subarray(prefix)),
      ),
    );
    const out = new Uint8Array(prefix + sealed.byteLength + TRAILER_BYTES);
    out.set(plain.subarray(0, prefix), 0);
    out.set(sealed, prefix);
    out.set(iv, prefix + sealed.byteLength);
    out[out.byteLength - 2] = prefix;
    out[out.byteLength - 1] = held.id;
    return out.buffer;
  }

  private nextIv(): Uint8Array {
    const iv = new Uint8Array(IV_BYTES);
    iv.set(this.salt, 0);
    new DataView(iv.buffer).setBigUint64(4, this.counter);
    this.counter += 1n;
    return iv;
  }
}

/** The key id a frame names, or `null` when it is too short to be one of ours. */
export function frameKeyId(frame: ArrayBuffer): number | null {
  const data = new Uint8Array(frame);
  if (data.byteLength < TRAILER_BYTES + TAG_BYTES) return null;
  return data[data.byteLength - 1] ?? null;
}

/**
 * Decrypts the frames one person sends, under whichever of their keys a frame
 * names. A rotation adds the new key before anyone sends under it and drops
 * the old one a few seconds later, so nobody hears a gap.
 */
export class FrameDecryptor {
  private readonly keys = new Map<number, CryptoKey>();

  addKey(id: number, key: CryptoKey): void {
    checkKeyId(id);
    this.keys.set(id, key);
  }

  dropKey(id: number): void {
    this.keys.delete(id);
  }

  hasKey(id: number): boolean {
    return this.keys.has(id);
  }

  /** The frame as it was encoded, or `null` when it can't be read (drop it). */
  async decrypt(frame: ArrayBuffer): Promise<ArrayBuffer | null> {
    const data = new Uint8Array(frame);
    const id = frameKeyId(frame);
    if (id === null) return null;
    const key = this.keys.get(id);
    if (!key) return null;
    const prefix = data[data.byteLength - 2] ?? 0;
    const ivAt = data.byteLength - TRAILER_BYTES;
    if (prefix > ivAt - TAG_BYTES) return null;
    try {
      const plain = new Uint8Array(
        await crypto.subtle.decrypt(
          {
            name: "AES-GCM",
            iv: bytes(data.subarray(ivAt, ivAt + IV_BYTES)),
            additionalData: bytes(data.subarray(0, prefix)),
            tagLength: TAG_BYTES * 8,
          },
          key,
          bytes(data.subarray(prefix, ivAt)),
        ),
      );
      const out = new Uint8Array(prefix + plain.byteLength);
      out.set(data.subarray(0, prefix), 0);
      out.set(plain, prefix);
      return out.buffer;
    } catch {
      return null; // tampered with, or a key that shares its id
    }
  }
}

function checkKeyId(id: number): void {
  if (!Number.isInteger(id) || id < 0 || id >= KEY_ID_MODULO) {
    throw new RangeError("a key id is a whole number from 0 to 255");
  }
}

/** A copy WebCrypto takes as a plain `ArrayBuffer`-backed view. */
function bytes(view: Uint8Array): Uint8Array<ArrayBuffer> {
  return new Uint8Array(view);
}
