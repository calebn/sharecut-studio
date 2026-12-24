/**
 * End-to-end encryption of the live room through the media server (#6557,
 * docs/record-sfu.md "Privacy"). Each encoded frame is encrypted in the
 * browser before it leaves and decrypted after it arrives, so the media server
 * forwards frames it cannot read.
 *
 * The room shares one secret, the room key. Each person encrypts each kind of
 * media under its own key derived from it (HKDF with the room key's epoch,
 * their participant id and "audio" or "video"), so no two people or tracks share a
 * key, and a frame moved from one track to another fails to decrypt. A frame
 * keeps its first bytes readable (the VP8 header, the Opus table of contents),
 * as Jitsi and LiveKit do, so the media server can still find key frames and
 * switch simulcast layers; those bytes are authenticated, not hidden. Only VP8
 * and Opus are sealed: another codec's packetizer reads bytes inside the frame
 * (H.264 start codes, AV1 OBUs) that encryption would scramble, so such frames
 * are refused, never sent in the clear.
 *
 * The rest is AES-GCM. The 12-byte IV is 8 random bytes for each encryptor
 * and a 4-byte frame counter, so encryptors that share a key (a second tab, a
 * reloaded page) collide only with odds of about n² in 2⁶⁵, and an encryptor
 * stops rather than reuse an IV after 2³² frames (about four years of video).
 * A trailer carries the IV, how many bytes were left readable and the key id:
 *
 *   [readable prefix][ciphertext + 16-byte tag][IV (12)][prefix length (1)][key id (1)]
 *
 * A receiver keeps a replay window per encryptor (up to 32 per key), so the
 * media server can't play an earlier frame again. A person in the room could
 * fill another's 32 slots with frames of their own and silence them until the
 * next rotation; the media server alone can't, as only frames that decrypt
 * take a slot. Everyone holds the room key, so a person in the
 * room could forge another's frames, as with Jitsi and LiveKit; the media
 * server still sees frame sizes and timing.
 */

export const ROOM_KEY_BYTES = 32;
const IV_BYTES = 12;
const SALT_BYTES = 8;
const TAG_BYTES = 16;
const TRAILER_BYTES = IV_BYTES + 2;
/** Key ids wrap at a byte; a rotation keeps the last few, so a wrap never collides. */
export const KEY_ID_MODULO = 256;
const COUNTER_LIMIT = 2 ** 32;
/** Frames this far behind the newest one from an encryptor still decrypt (late packets). */
export const REPLAY_WINDOW = 128;
/**
 * Encryptors accepted per key: one per tab or page load that sends under it.
 * Frames from more are refused, never let in by forgetting an older one,
 * since a forgotten encryptor's frames could be played again. A rejoin
 * rotates the key, so this is far more than a real room needs.
 */
export const MAX_SENDERS_PER_KEY = 32;
const HKDF_SALT = new TextEncoder().encode("sharecut-live-e2ee-v1");

/** The codecs whose frames can be sealed; anything else is refused. */
export type LiveCodec = "vp8" | "opus";
export type LiveMedia = "audio" | "video";

/** What a frame is, as the encoded-frame transform reads it. */
export type FrameInfo = {
  readonly codec: LiveCodec;
  readonly keyFrame?: boolean;
};

/** The codec named by an encoded frame's MIME type, or `null` for one that can't be sealed. */
export function liveCodecOf(mimeType: string | undefined): LiveCodec | null {
  const type = (mimeType ?? "").toLowerCase();
  if (type === "video/vp8") return "vp8";
  if (type === "audio/opus") return "opus";
  return null;
}

/**
 * Bytes left readable: a VP8 key frame's 10-byte header (frame tag, start
 * code, size), a delta frame's 3-byte frame tag, an Opus packet's TOC byte.
 */
export function readablePrefixBytes(info: FrameInfo): number {
  if (info.codec === "opus") return 1;
  return info.keyFrame ? 10 : 3;
}

/** A fresh room key from the browser's random source. */
export function newRoomKey(): Uint8Array {
  return crypto.getRandomValues(new Uint8Array(ROOM_KEY_BYTES));
}

/** `senderId`'s AES-GCM key for their `media` under the room key of `epoch`. */
export async function senderKey(
  roomKey: Uint8Array,
  senderId: string,
  epoch: number,
  media: LiveMedia,
): Promise<CryptoKey> {
  if (roomKey.byteLength !== ROOM_KEY_BYTES) {
    throw new RangeError("a room key is 32 bytes");
  }
  checkEpoch(epoch);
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
      info: new TextEncoder().encode(JSON.stringify([epoch, senderId, media])),
    },
    base,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

/** A sender key and the epoch of the room key it came from. */
export type EpochKey = { readonly epoch: number; readonly key: CryptoKey };

/** Thrown when an encryptor has used every IV it may: rotate the key. */
export class FrameCounterExhausted extends Error {}

/** Encrypts one track's outgoing frames. */
export class FrameEncryptor {
  private salt = crypto.getRandomValues(new Uint8Array(SALT_BYTES));
  private counter = 0;
  private key: EpochKey | null = null;
  /** The last key sent under, kept across a pause so a resume keeps its IV space. */
  private lastKey: CryptoKey | null = null;

  /**
   * The key frames go out under from now on; `null` pauses sending (a mute).
   * Only a new key starts a new IV space, so pausing and resuming under the
   * same key doesn't use up the receivers' encryptor slots. "Same" is the same
   * `CryptoKey` object: keep the one `senderKey` gave, as deriving it again
   * makes a new object and so a new IV space and slot.
   */
  setKey(next: EpochKey | null): void {
    if (next) checkEpoch(next.epoch);
    if (next && next.key !== this.lastKey) {
      this.salt = crypto.getRandomValues(new Uint8Array(SALT_BYTES));
      this.counter = 0;
      this.lastKey = next.key;
    }
    this.key = next;
  }

  get epoch(): number | null {
    return this.key?.epoch ?? null;
  }

  /**
   * The frame as it goes on the wire, or `null` when it must not be sent: no
   * key yet, or a codec that can't be sealed.
   */
  async encrypt(
    frame: ArrayBuffer,
    info: FrameInfo | null,
  ): Promise<ArrayBuffer | null> {
    const held = this.key;
    if (!held || info === null) return null;
    if (this.counter >= COUNTER_LIMIT) throw new FrameCounterExhausted();
    const plain = new Uint8Array(frame);
    // A frame shorter than its header goes out readable and authenticated.
    const prefix = Math.min(readablePrefixBytes(info), plain.byteLength);
    const iv = new Uint8Array(IV_BYTES);
    iv.set(this.salt, 0);
    new DataView(iv.buffer).setUint32(SALT_BYTES, this.counter);
    this.counter += 1;
    const sealed = new Uint8Array(
      await crypto.subtle.encrypt(
        {
          name: "AES-GCM",
          iv,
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
    out[out.byteLength - 1] = held.epoch % KEY_ID_MODULO;
    return out.buffer;
  }
}

/** The key id a frame names, or `null` when it is too short to be one of ours. */
export function frameKeyId(frame: ArrayBuffer): number | null {
  const data = new Uint8Array(frame);
  if (data.byteLength < TRAILER_BYTES + TAG_BYTES) return null;
  return data[data.byteLength - 1] ?? null;
}

/** Which counters one encryptor has already delivered, within the window. */
type ReplayState = { newest: number; seen: Set<number> };

/**
 * Decrypts the frames one person sends of one kind of media, under whichever
 * of their keys a frame names. A rotation adds the new key before anyone sends
 * under it and drops the old one a few seconds later, so nobody hears a gap.
 * Keep one for each person and kind for the whole room, not one per track, so
 * a track the media server ends and offers again keeps its replay window.
 */
export class FrameDecryptor {
  /** The key held for each key id, with its epoch. */
  private readonly keys = new Map<number, EpochKey>();
  private readonly replay = new Map<number, Map<string, ReplayState>>();

  /**
   * Holds the key of `epoch`. The key already held for that epoch stays, with
   * its replay window, so a seal delivered again can't reset it. A later epoch
   * whose key id comes round again (every 256) replaces an older one; an
   * earlier epoch than the one held for its id is refused. True when held.
   * An equal epoch keeps the key already held even if `key` differs, so check
   * a seal's key digest before adding (`unwrapRoomKey` does, given the latest).
   */
  addKey(epoch: number, key: CryptoKey): boolean {
    checkEpoch(epoch);
    const id = epoch % KEY_ID_MODULO;
    const held = this.keys.get(id);
    if (held && held.epoch >= epoch) return held.epoch === epoch;
    this.keys.set(id, { epoch, key });
    this.replay.delete(id);
    return true;
  }

  /** Lets go of the key of `epoch`, if it is still the one held for its id. */
  dropKey(epoch: number): void {
    const id = epoch % KEY_ID_MODULO;
    if (this.keys.get(id)?.epoch !== epoch) return;
    this.keys.delete(id);
    this.replay.delete(id);
  }

  hasKey(epoch: number): boolean {
    return this.keys.get(epoch % KEY_ID_MODULO)?.epoch === epoch;
  }

  /** The frame as it was encoded, or `null` when it can't be read or was seen (drop it). */
  async decrypt(frame: ArrayBuffer): Promise<ArrayBuffer | null> {
    const data = new Uint8Array(frame);
    const id = frameKeyId(frame);
    if (id === null) return null;
    const held = this.keys.get(id);
    if (!held) return null;
    const key = held.key;
    const prefix = data[data.byteLength - 2] ?? 0;
    const ivAt = data.byteLength - TRAILER_BYTES;
    if (prefix > ivAt - TAG_BYTES) return null;
    const iv = data.slice(ivAt, ivAt + IV_BYTES);
    const salt = hex(iv.subarray(0, SALT_BYTES));
    const counter = new DataView(iv.buffer).getUint32(SALT_BYTES);
    if (!this.fresh(id, salt, counter)) return null;
    let plain: Uint8Array;
    try {
      plain = new Uint8Array(
        await crypto.subtle.decrypt(
          {
            name: "AES-GCM",
            iv,
            additionalData: bytes(data.subarray(0, prefix)),
            tagLength: TAG_BYTES * 8,
          },
          key,
          bytes(data.subarray(prefix, ivAt)),
        ),
      );
    } catch {
      return null; // changed, from another track, or a key that shares its id
    }
    // Only a frame that decrypted moves the window, so junk can't push real
    // frames out; checked again, as another frame may have landed meanwhile.
    if (this.keys.get(id) !== held || !this.fresh(id, salt, counter)) {
      return null;
    }
    this.remember(id, salt, counter);
    const out = new Uint8Array(prefix + plain.byteLength);
    out.set(data.subarray(0, prefix), 0);
    out.set(plain, prefix);
    return out.buffer;
  }

  private fresh(id: number, salt: string, counter: number): boolean {
    const senders = this.replay.get(id);
    const state = senders?.get(salt);
    if (!state) return (senders?.size ?? 0) < MAX_SENDERS_PER_KEY;
    if (counter > state.newest) return true;
    return counter > state.newest - REPLAY_WINDOW && !state.seen.has(counter);
  }

  private remember(id: number, salt: string, counter: number): void {
    let senders = this.replay.get(id);
    if (!senders) {
      senders = new Map();
      this.replay.set(id, senders);
    }
    let state = senders.get(salt);
    if (!state) {
      state = { newest: counter, seen: new Set() };
      senders.set(salt, state);
    }
    state.seen.add(counter);
    if (counter > state.newest) state.newest = counter;
    for (const old of state.seen) {
      if (old <= state.newest - REPLAY_WINDOW) state.seen.delete(old);
    }
  }
}

/** The largest epoch: they count up from 0 in 32 bits. */
export const MAX_EPOCH = 2 ** 32 - 1;

export function checkEpoch(epoch: number): void {
  if (!Number.isInteger(epoch) || epoch < 0 || epoch > MAX_EPOCH) {
    throw new RangeError("an epoch is a whole number from 0 to 2^32 - 1");
  }
}

function hex(view: Uint8Array): string {
  return Array.from(view, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** A copy WebCrypto takes as a plain `ArrayBuffer`-backed view. */
function bytes(view: Uint8Array): Uint8Array<ArrayBuffer> {
  return new Uint8Array(view);
}
