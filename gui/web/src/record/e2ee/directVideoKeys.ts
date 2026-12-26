import { checkEpoch, ROOM_KEY_BYTES } from "./frameCrypto";
import type { RoomKeySink } from "./roomKeys";

/**
 * The keys that seal a guest's camera recording on its way straight to the
 * host's page (#6041). They come from the live room's keys, so the relay that
 * carries the connection's messages can't read the video, and they change when
 * the room's key does. A room key itself is never kept here: only a base that
 * can derive and can't be read out.
 */

const INFO = "sharecut direct video v1";
const SALT = new Uint8Array(32);

export type DirectVideoKey = {
  readonly epoch: number;
  readonly key: CryptoKey;
};

export class DirectVideoKeys implements RoomKeySink {
  private readonly bases = new Map<number, CryptoKey>();
  private readonly listeners = new Set<() => void>();
  private sendEpoch: number | null = null;
  private generation = 0;

  async addRoomKey(epoch: number, roomKey: Uint8Array): Promise<void> {
    checkEpoch(epoch);
    if (roomKey.byteLength !== ROOM_KEY_BYTES) {
      throw new RangeError("a room key is 32 bytes");
    }
    const { generation } = this;
    const base = await crypto.subtle.importKey(
      "raw",
      new Uint8Array(roomKey),
      "HKDF",
      false,
      ["deriveKey"],
    );
    if (generation === this.generation) this.bases.set(epoch, base);
  }

  async setSendEpoch(epoch: number): Promise<void> {
    this.sendEpoch = epoch;
    for (const listener of [...this.listeners]) listener();
  }

  async dropEpoch(epoch: number): Promise<void> {
    this.bases.delete(epoch);
    if (this.sendEpoch === epoch) this.sendEpoch = null;
  }

  clear(): void {
    this.generation += 1;
    this.bases.clear();
    this.sendEpoch = null;
  }

  /** Told each time the room starts to send under a key. */
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** The newest room key this page holds, or null without one. */
  newestEpoch(): number | null {
    return this.bases.size > 0 ? Math.max(...this.bases.keys()) : null;
  }

  /** The key `participantId`'s video is sealed under in `epoch`, or null without that room key. */
  async keyOf(participantId: string, epoch: number): Promise<CryptoKey | null> {
    const base = this.bases.get(epoch);
    if (!base) return null;
    return crypto.subtle.deriveKey(
      {
        name: "HKDF",
        hash: "SHA-256",
        salt: SALT,
        info: new TextEncoder().encode(
          JSON.stringify([INFO, epoch, participantId]),
        ),
      },
      base,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"],
    );
  }

  /** The key to seal under now, or null without one. */
  async sendKey(participantId: string): Promise<DirectVideoKey | null> {
    const epoch = this.sendEpoch;
    const key = epoch === null ? null : await this.keyOf(participantId, epoch);
    return epoch === null || key === null ? null : { epoch, key };
  }

  /** Whether there is a key to send under, after waiting up to `waitMs` for the room's first. */
  async sends(waitMs: number): Promise<boolean> {
    if (this.sendEpoch === null) {
      await new Promise<void>((resolve) => {
        const done = () => {
          clearTimeout(timer);
          unsubscribe();
          resolve();
        };
        const timer = setTimeout(done, waitMs);
        const unsubscribe = this.subscribe(done);
      });
    }
    return this.sendEpoch !== null;
  }
}

/** This page's room: filled by its live connection (`liveTransport.ts`), empty without one. */
export const directVideoKeys = new DirectVideoKeys();

/** Hands each room key to the live connection first, then to the video's keys. */
export function alsoForVideo(live: RoomKeySink): RoomKeySink {
  return {
    async addRoomKey(epoch, roomKey) {
      const own = directVideoKeys.addRoomKey(epoch, roomKey);
      await Promise.all([live.addRoomKey(epoch, roomKey), own]);
    },
    async setSendEpoch(epoch) {
      await live.setSendEpoch(epoch);
      await directVideoKeys.setSendEpoch(epoch);
    },
    async dropEpoch(epoch) {
      await live.dropEpoch(epoch);
      await directVideoKeys.dropEpoch(epoch);
    },
  };
}
