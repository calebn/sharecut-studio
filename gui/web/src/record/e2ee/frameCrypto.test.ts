import { describe, expect, it } from "vitest";
import {
  FrameCounterExhausted,
  FrameDecryptor,
  FrameEncryptor,
  type FrameInfo,
  frameKeyId,
  type LiveMedia,
  liveCodecOf,
  MAX_SENDERS_PER_KEY,
  newRoomKey,
  REPLAY_WINDOW,
  readablePrefixBytes,
  senderKey,
} from "./frameCrypto";

const frame = (n: number, seed = 7): ArrayBuffer =>
  Uint8Array.from({ length: n }, (_, i) => (i * 31 + seed) % 256).buffer;

const OPUS: FrameInfo = { codec: "opus" };
const VP8_KEY: FrameInfo = { codec: "vp8", keyFrame: true };
const VP8_DELTA: FrameInfo = { codec: "vp8", keyFrame: false };

async function pair(
  roomKey = newRoomKey(),
  sender = "p_ava",
  keyId = 1,
  media: LiveMedia = "video",
) {
  const enc = new FrameEncryptor();
  enc.setKey({
    epoch: keyId,
    key: await senderKey(roomKey, sender, keyId, media),
  });
  const dec = new FrameDecryptor();
  dec.addKey(keyId, await senderKey(roomKey, sender, keyId, media));
  return { enc, dec, roomKey };
}

async function seal(enc: FrameEncryptor, info: FrameInfo, n = 200) {
  return (await enc.encrypt(frame(n), info)) as ArrayBuffer;
}

function flip(data: Uint8Array, at: number): ArrayBuffer {
  const copy = data.slice();
  copy[at] = (copy[at] ?? 0) ^ 1;
  return copy.buffer;
}

describe("live frame encryption (#6557)", () => {
  it("a frame comes back as it was encoded", async () => {
    const video = await pair();
    const audio = await pair(video.roomKey, "p_ava", 1, "audio");
    for (const [p, info] of [
      [audio, OPUS],
      [video, VP8_KEY],
      [video, VP8_DELTA],
    ] as const) {
      const plain = frame(1200);
      const sealed = (await p.enc.encrypt(plain, info)) as ArrayBuffer;
      expect(
        new Uint8Array((await p.dec.decrypt(sealed)) as ArrayBuffer),
      ).toEqual(new Uint8Array(plain));
    }
  });

  it("leaves the header the media server reads in the clear, and hides the rest", async () => {
    const { enc } = await pair();
    const plain = new Uint8Array(frame(400));
    const sealed = new Uint8Array(
      (await enc.encrypt(plain.buffer, VP8_KEY)) as ArrayBuffer,
    );
    expect(readablePrefixBytes(VP8_KEY)).toBe(10);
    expect(readablePrefixBytes(VP8_DELTA)).toBe(3);
    expect(readablePrefixBytes(OPUS)).toBe(1);
    expect(sealed.subarray(0, 10)).toEqual(plain.subarray(0, 10));
    expect(sealed.subarray(10, 40)).not.toEqual(plain.subarray(10, 40));
    // Prefix, ciphertext of the same length, a 16-byte tag, the 14-byte trailer.
    expect(sealed.byteLength).toBe(400 + 16 + 14);
    expect(frameKeyId(sealed.buffer)).toBe(1);
  });

  it("only VP8 and Opus are sealed; any other codec is never sent", async () => {
    expect(liveCodecOf("video/VP8")).toBe("vp8");
    expect(liveCodecOf("audio/opus")).toBe("opus");
    for (const mime of [
      "video/H264",
      "video/AV1",
      "video/VP9",
      "audio/red",
      undefined,
    ]) {
      expect(liveCodecOf(mime)).toBeNull();
    }
    const { enc } = await pair();
    expect(await enc.encrypt(frame(100), null)).toBeNull();
  });

  it("never repeats an IV: 8 random bytes per encryptor and a counter", async () => {
    const { enc } = await pair();
    const a = new Uint8Array(await seal(enc, OPUS, 64));
    const b = new Uint8Array(await seal(enc, OPUS, 64));
    const ivA = a.subarray(-14, -2);
    const ivB = b.subarray(-14, -2);
    expect(ivA.subarray(0, 8)).toEqual(ivB.subarray(0, 8));
    expect(new DataView(ivB.slice().buffer).getUint32(8)).toBe(1);
    expect(a).not.toEqual(b);
    const other = await pair();
    const c = new Uint8Array(await seal(other.enc, OPUS, 64));
    expect(c.subarray(-14, -6)).not.toEqual(ivA.subarray(0, 8));
  });

  it("stops rather than reuse an IV once the counter runs out", async () => {
    const { enc } = await pair();
    (enc as unknown as { counter: number }).counter = 2 ** 32;
    await expect(enc.encrypt(frame(10), OPUS)).rejects.toThrow(
      FrameCounterExhausted,
    );
  });

  it("refuses a frame whose readable header, body or trailer was changed", async () => {
    const { enc, dec } = await pair();
    const sealed = new Uint8Array(await seal(enc, VP8_KEY, 300));
    expect(await dec.decrypt(flip(sealed, 2))).toBeNull(); // header
    expect(await dec.decrypt(flip(sealed, 50))).toBeNull(); // body
    expect(await dec.decrypt(flip(sealed, sealed.byteLength - 2))).toBeNull(); // prefix length
    expect(await dec.decrypt(flip(sealed, sealed.byteLength - 5))).toBeNull(); // IV
  });

  it("each person and each track has its own key", async () => {
    const roomKey = newRoomKey();
    const ava = await pair(roomKey, "p_ava");
    const bea = await pair(roomKey, "p_bea");
    const avaAudio = await pair(roomKey, "p_ava", 1, "audio");
    const sealed = await seal(ava.enc, VP8_DELTA);
    expect(await bea.dec.decrypt(sealed)).toBeNull();
    // A video frame moved onto the audio track doesn't read there.
    expect(await avaAudio.dec.decrypt(sealed)).toBeNull();
    expect(await ava.dec.decrypt(sealed)).not.toBeNull();
  });

  it("a frame played again is dropped; a late one within the window still reads", async () => {
    const { enc, dec } = await pair();
    const first = await seal(enc, OPUS);
    const second = await seal(enc, OPUS);
    expect(await dec.decrypt(second)).not.toBeNull();
    expect(await dec.decrypt(first)).not.toBeNull(); // late, not seen
    expect(await dec.decrypt(first)).toBeNull(); // played again
    expect(await dec.decrypt(second)).toBeNull();
  });

  it("a frame older than the window is dropped", async () => {
    const { enc, dec } = await pair();
    const old = await seal(enc, OPUS);
    let last: ArrayBuffer = old;
    for (let i = 0; i < REPLAY_WINDOW; i += 1) last = await seal(enc, OPUS);
    expect(await dec.decrypt(last)).not.toBeNull();
    expect(await dec.decrypt(old)).toBeNull();
  });

  it("a frame that fails to decrypt doesn't move the window", async () => {
    const { enc, dec } = await pair();
    const good = await seal(enc, OPUS);
    expect(await dec.decrypt(flip(new Uint8Array(good), 5))).toBeNull();
    expect(await dec.decrypt(good)).not.toBeNull();
  });

  it("too many encryptors under one key are refused, never let in by forgetting one", async () => {
    const roomKey = newRoomKey();
    const { enc, dec } = await pair(roomKey);
    const first = await seal(enc, OPUS);
    expect(await dec.decrypt(first)).not.toBeNull();
    const key = await senderKey(roomKey, "p_ava", 1, "video");
    for (let i = 1; i < MAX_SENDERS_PER_KEY; i += 1) {
      const other = new FrameEncryptor();
      other.setKey({ epoch: 1, key });
      expect(await dec.decrypt(await seal(other, OPUS))).not.toBeNull();
    }
    const oneTooMany = new FrameEncryptor();
    oneTooMany.setKey({ epoch: 1, key });
    expect(await dec.decrypt(await seal(oneTooMany, OPUS))).toBeNull();
    expect(await dec.decrypt(first)).toBeNull(); // still remembered
  });

  it("a key added again keeps its replay window", async () => {
    const roomKey = newRoomKey();
    const { enc, dec } = await pair(roomKey);
    const sealed = await seal(enc, OPUS);
    expect(await dec.decrypt(sealed)).not.toBeNull();
    // The key it holds for epoch 1 stays, window and all.
    expect(dec.addKey(1, await senderKey(roomKey, "p_ava", 1, "video"))).toBe(
      true,
    );
    expect(await dec.decrypt(sealed)).toBeNull();
  });

  it("muting and unmuting under one key keeps the encryptor's slot", async () => {
    const { enc, dec, roomKey } = await pair();
    const key = await senderKey(roomKey, "p_ava", 1, "video");
    const salts = new Set<string>();
    for (let i = 0; i < 40; i += 1) {
      enc.setKey(null);
      expect(await enc.encrypt(frame(20), OPUS)).toBeNull();
      enc.setKey({ epoch: 1, key });
      const sealed = new Uint8Array(await seal(enc, OPUS));
      salts.add(sealed.subarray(-14, -6).join(","));
      expect(await dec.decrypt(sealed.buffer)).not.toBeNull();
    }
    expect(salts.size).toBe(1);
  });

  it("a later epoch whose key id comes round again replaces the older key", async () => {
    const roomKey = newRoomKey();
    const later = newRoomKey();
    const { dec } = await pair(roomKey, "p_ava", 1);
    const enc = new FrameEncryptor();
    enc.setKey({
      epoch: 257,
      key: await senderKey(later, "p_ava", 257, "video"),
    });
    const sealed = await seal(enc, OPUS);
    expect(frameKeyId(sealed)).toBe(1);
    expect(await dec.decrypt(sealed)).toBeNull();
    expect(dec.addKey(257, await senderKey(later, "p_ava", 257, "video"))).toBe(
      true,
    );
    expect(dec.hasKey(257)).toBe(true);
    expect(dec.hasKey(1)).toBe(false);
    expect(await dec.decrypt(sealed)).not.toBeNull();
    // The older epoch can't come back over it.
    expect(dec.addKey(1, await senderKey(roomKey, "p_ava", 1, "video"))).toBe(
      false,
    );
    dec.dropKey(1); // not the one held: nothing happens
    expect(dec.hasKey(257)).toBe(true);
  });

  it("a frame still decrypting when its key is dropped is dropped too", async () => {
    const { enc, dec } = await pair();
    const sealed = await seal(enc, OPUS);
    const pending = dec.decrypt(sealed);
    dec.dropKey(1);
    expect(await pending).toBeNull();
    expect(dec.hasKey(1)).toBe(false);
  });

  it("a rotation reads old and new frames while both keys are held, then only the new", async () => {
    const roomKey = newRoomKey();
    const next = newRoomKey();
    const { enc, dec } = await pair(roomKey, "p_ava", 1);
    const old = await seal(enc, OPUS);
    dec.addKey(2, await senderKey(next, "p_ava", 2, "video"));
    enc.setKey({ epoch: 2, key: await senderKey(next, "p_ava", 2, "video") });
    const fresh = await seal(enc, OPUS);
    expect(frameKeyId(fresh)).toBe(2);
    expect(await dec.decrypt(old)).not.toBeNull();
    expect(await dec.decrypt(fresh)).not.toBeNull();
    dec.dropKey(1);
    expect(dec.hasKey(1)).toBe(false);
    expect(await dec.decrypt(old)).toBeNull();
  });

  it("sends nothing without a key, and reads nothing it has no key for", async () => {
    const enc = new FrameEncryptor();
    expect(enc.epoch).toBeNull();
    expect(await enc.encrypt(frame(100), OPUS)).toBeNull();
    expect(await new FrameDecryptor().decrypt(frame(100))).toBeNull();
    expect(await new FrameDecryptor().decrypt(frame(10))).toBeNull();
  });

  it("a frame shorter than its header goes out readable but authenticated", async () => {
    const { enc, dec } = await pair();
    const tiny = frame(2);
    const sealed = (await enc.encrypt(tiny, VP8_KEY)) as ArrayBuffer;
    expect(new Uint8Array((await dec.decrypt(sealed)) as ArrayBuffer)).toEqual(
      new Uint8Array(tiny),
    );
    expect(await dec.decrypt(flip(new Uint8Array(sealed), 0))).toBeNull();
  });

  it("refuses a room key of the wrong size or an epoch past 32 bits", async () => {
    await expect(
      senderKey(new Uint8Array(16), "p_ava", 1, "audio"),
    ).rejects.toThrow(RangeError);
    await expect(
      senderKey(newRoomKey(), "p_ava", 2 ** 32, "audio"),
    ).rejects.toThrow(RangeError);
  });
});
