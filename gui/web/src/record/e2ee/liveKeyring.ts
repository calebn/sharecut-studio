import {
  checkEpoch,
  FrameDecryptor,
  FrameEncryptor,
  type LiveMedia,
  liveCodecOf,
  ROOM_KEY_BYTES,
  senderKey,
} from "./frameCrypto";

/**
 * The keys one browser holds for the live room, and the steps that seal and
 * open its encoded frames (#6557, docs/record-sfu.md "Privacy"). It runs
 * wherever the frames are transformed: in the encryption worker, or on the
 * page for engines without `RTCRtpScriptTransform`.
 *
 * Room keys are held by epoch. A new one is added to every decryptor first,
 * and senders move to it only when told (`setSendEpoch`), a few seconds later,
 * so everyone can read it before anyone sends under it. Each sender key is
 * derived once and kept, so a mute and unmute under one key keep their IV
 * space. A frame that can't be sealed or opened is dropped: nothing goes out,
 * or is played, in the clear.
 */

/** An encoded frame as the transform hands it over (audio or video). */
export type EncodedFrameLike = {
  data: ArrayBuffer;
  readonly type?: string;
  getMetadata?: () => { mimeType?: string };
};

/**
 * Room keys kept for reading. A key stays for the switch delay and the old key
 * grace after the next one (1.5 + 10 seconds, `roomKeys.ts`), and rotations
 * come at most every 2 seconds, so up to 6 can still be in use, plus margin.
 */
export const MAX_ROOM_KEYS = 8;

export class LiveKeyring {
  private readonly roomKeys = new Map<number, Uint8Array>();
  private readonly sendKeys = new Map<number, Map<LiveMedia, CryptoKey>>();
  private readonly encryptors = new Map<LiveMedia, FrameEncryptor>();
  private readonly decryptors = new Map<string, FrameDecryptor>();
  /** A decryptor's keys being derived; its first frames wait for them. */
  private readonly deriving = new Map<string, Promise<void>>();
  private sendEpoch: number | null = null;
  private sending = true;

  private readonly localId: string;

  constructor(localId: string) {
    this.localId = localId;
  }

  /** Adds the room key of `epoch` for reading; senders keep their key until `setSendEpoch`. */
  async addRoomKey(epoch: number, roomKey: Uint8Array): Promise<void> {
    checkEpoch(epoch);
    if (roomKey.byteLength !== ROOM_KEY_BYTES) {
      throw new RangeError("a room key is 32 bytes");
    }
    if (this.roomKeys.has(epoch)) return;
    const held = new Uint8Array(roomKey);
    const local = new Map<LiveMedia, CryptoKey>();
    for (const media of ["audio", "video"] as const) {
      local.set(media, await senderKey(held, this.localId, epoch, media));
    }
    // Held only once its send keys exist, so a failed derivation can be retried.
    this.roomKeys.set(epoch, held);
    this.sendKeys.set(epoch, local);
    for (const [slot, dec] of this.decryptors) {
      const [peerId, media] = parseSlot(slot);
      dec.addKey(epoch, await senderKey(held, peerId, epoch, media));
    }
    // Keep a few: the oldest go once there are more, never the one sent under.
    const spare = [...this.roomKeys.keys()]
      .filter((e) => e !== this.sendEpoch)
      .sort((a, b) => a - b);
    while (this.roomKeys.size > MAX_ROOM_KEYS && spare.length > 0) {
      this.dropEpoch(spare.shift() as number);
    }
  }

  /** Senders seal under the room key of `epoch` from now on. */
  setSendEpoch(epoch: number): void {
    checkEpoch(epoch);
    if (!this.sendKeys.has(epoch)) {
      throw new RangeError("no room key for that epoch");
    }
    this.sendEpoch = epoch;
    for (const [media, enc] of this.encryptors) this.applySendKey(media, enc);
  }

  /** Lets go of the room key of `epoch` (a few seconds after a rotation). */
  dropEpoch(epoch: number): void {
    this.roomKeys.get(epoch)?.fill(0);
    this.roomKeys.delete(epoch);
    this.sendKeys.delete(epoch);
    for (const dec of this.decryptors.values()) dec.dropKey(epoch);
    if (this.sendEpoch === epoch) {
      this.sendEpoch = null;
      for (const enc of this.encryptors.values()) enc.setKey(null);
    }
  }

  /** Pauses sealing (nothing is sent) without changing keys, as for a mute. */
  setSending(sending: boolean): void {
    this.sending = sending;
    for (const [media, enc] of this.encryptors) this.applySendKey(media, enc);
  }

  get epoch(): number | null {
    return this.sendEpoch;
  }

  /** Seals one outgoing frame in place; false drops it. */
  async seal(
    frame: EncodedFrameLike,
    media: LiveMedia,
    codecHint?: string,
  ): Promise<boolean> {
    const enc = this.encryptorFor(media);
    const mime = frame.getMetadata?.().mimeType ?? codecHint;
    const codec = liveCodecOf(mime);
    if (codec === null) return false;
    if (codec !== (media === "audio" ? "opus" : "vp8")) return false;
    if (frame.type === "empty") return false;
    const sealed = await enc.encrypt(
      frame.data,
      codec === "opus" ? { codec } : { codec, keyFrame: frame.type === "key" },
    );
    if (sealed === null) return false;
    frame.data = sealed;
    return true;
  }

  /** Opens one incoming frame in place; false drops it. */
  async open(
    frame: EncodedFrameLike,
    peerId: string,
    media: LiveMedia,
  ): Promise<boolean> {
    if (peerId === this.localId) return false;
    const slot = slotOf(peerId, media);
    const dec = this.decryptorFor(peerId, media);
    await this.deriving.get(slot);
    const plain = await dec.decrypt(frame.data);
    if (plain === null) return false;
    frame.data = plain;
    return true;
  }

  /** Forgets everything, the keys wiped first. */
  clear(): void {
    for (const key of this.roomKeys.values()) key.fill(0);
    this.roomKeys.clear();
    this.sendKeys.clear();
    this.decryptors.clear();
    this.deriving.clear();
    for (const enc of this.encryptors.values()) enc.setKey(null);
    this.encryptors.clear();
    this.sendEpoch = null;
  }

  private encryptorFor(media: LiveMedia): FrameEncryptor {
    let enc = this.encryptors.get(media);
    if (!enc) {
      enc = new FrameEncryptor();
      this.encryptors.set(media, enc);
      this.applySendKey(media, enc);
    }
    return enc;
  }

  private applySendKey(media: LiveMedia, enc: FrameEncryptor): void {
    const epoch = this.sendEpoch;
    const key =
      epoch === null ? undefined : this.sendKeys.get(epoch)?.get(media);
    enc.setKey(this.sending && epoch !== null && key ? { epoch, key } : null);
  }

  /** One per person and kind for the room, so its replay window outlives a track. */
  private decryptorFor(peerId: string, media: LiveMedia): FrameDecryptor {
    const slot = slotOf(peerId, media);
    const held = this.decryptors.get(slot);
    if (held) return held;
    const made = new FrameDecryptor();
    this.decryptors.set(slot, made);
    const keys = [...this.roomKeys].map(async ([epoch, roomKey]) => {
      const key = await senderKey(roomKey, peerId, epoch, media);
      // Still the same decryptor and the same key: the room may have moved on.
      if (
        this.decryptors.get(slot) === made &&
        this.roomKeys.get(epoch) === roomKey
      ) {
        made.addKey(epoch, key);
      }
    });
    const ready = Promise.all(keys).then(
      () => undefined,
      () => undefined,
    );
    this.deriving.set(slot, ready);
    void ready.then(() => {
      if (this.deriving.get(slot) === ready) this.deriving.delete(slot);
    });
    return made;
  }
}

function slotOf(peerId: string, media: LiveMedia): string {
  return JSON.stringify([peerId, media]);
}

function parseSlot(slot: string): [string, LiveMedia] {
  return JSON.parse(slot) as [string, LiveMedia];
}
