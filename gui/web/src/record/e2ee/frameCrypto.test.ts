import { describe, expect, it } from "vitest";
import {
  FrameDecryptor,
  FrameEncryptor,
  frameKeyId,
  newRoomKey,
  readablePrefixBytes,
  senderKey,
} from "./frameCrypto";

const frame = (n: number, seed = 7): ArrayBuffer =>
  Uint8Array.from({ length: n }, (_, i) => (i * 31 + seed) % 256).buffer;

async function pair(roomKey = newRoomKey(), sender = "p_ava", keyId = 1) {
  const enc = new FrameEncryptor();
  enc.setKey({ id: keyId, key: await senderKey(roomKey, sender, keyId) });
  const dec = new FrameDecryptor();
  dec.addKey(keyId, await senderKey(roomKey, sender, keyId));
  return { enc, dec, roomKey };
}

describe("live frame encryption (#6557)", () => {
  it("a frame comes back as it was encoded", async () => {
    const { enc, dec } = await pair();
    for (const kind of ["audio", "video-key", "video-delta"] as const) {
      const plain = frame(1200);
      const sealed = await enc.encrypt(plain, kind);
      expect(sealed).not.toBeNull();
      expect(
        new Uint8Array(
          (await dec.decrypt(sealed as ArrayBuffer)) as ArrayBuffer,
        ),
      ).toEqual(new Uint8Array(plain));
    }
  });

  it("leaves the header the media server reads in the clear, and hides the rest", async () => {
    const { enc } = await pair();
    const plain = new Uint8Array(frame(400));
    const sealed = new Uint8Array(
      (await enc.encrypt(plain.buffer, "video-key")) as ArrayBuffer,
    );
    expect(readablePrefixBytes("video-key")).toBe(10);
    expect(sealed.subarray(0, 10)).toEqual(plain.subarray(0, 10));
    expect(sealed.subarray(10, 40)).not.toEqual(plain.subarray(10, 40));
    // Prefix, ciphertext of the same length, a 16-byte tag, the 14-byte trailer.
    expect(sealed.byteLength).toBe(400 + 16 + 14);
    expect(frameKeyId(sealed.buffer)).toBe(1);
  });

  it("never repeats an IV, so equal frames never look alike", async () => {
    const { enc } = await pair();
    const a = new Uint8Array(
      (await enc.encrypt(frame(64), "audio")) as ArrayBuffer,
    );
    const b = new Uint8Array(
      (await enc.encrypt(frame(64), "audio")) as ArrayBuffer,
    );
    expect(a.subarray(-14, -2)).not.toEqual(b.subarray(-14, -2));
    expect(a).not.toEqual(b);
  });

  it("refuses a frame whose readable header or body was changed", async () => {
    const { enc, dec } = await pair();
    const sealed = new Uint8Array(
      (await enc.encrypt(frame(300), "video-key")) as ArrayBuffer,
    );
    const header = sealed.slice();
    header[2] = (header[2] ?? 0) ^ 1;
    expect(await dec.decrypt(header.buffer)).toBeNull();
    const body = sealed.slice();
    body[50] = (body[50] ?? 0) ^ 1;
    expect(await dec.decrypt(body.buffer)).toBeNull();
  });

  it("each person has their own key: another's frames don't read", async () => {
    const roomKey = newRoomKey();
    const ava = await pair(roomKey, "p_ava");
    const bea = await pair(roomKey, "p_bea");
    const sealed = (await ava.enc.encrypt(frame(200), "audio")) as ArrayBuffer;
    expect(await bea.dec.decrypt(sealed)).toBeNull();
    expect(await ava.dec.decrypt(sealed)).not.toBeNull();
  });

  it("a rotation reads old and new frames while both keys are held, then only the new", async () => {
    const roomKey = newRoomKey();
    const next = newRoomKey();
    const { enc, dec } = await pair(roomKey, "p_ava", 1);
    const old = (await enc.encrypt(frame(100), "audio")) as ArrayBuffer;
    dec.addKey(2, await senderKey(next, "p_ava", 2));
    enc.setKey({ id: 2, key: await senderKey(next, "p_ava", 2) });
    const fresh = (await enc.encrypt(frame(100), "audio")) as ArrayBuffer;
    expect(frameKeyId(fresh)).toBe(2);
    expect(await dec.decrypt(old)).not.toBeNull();
    expect(await dec.decrypt(fresh)).not.toBeNull();
    dec.dropKey(1);
    expect(await dec.decrypt(old)).toBeNull();
    expect(await dec.decrypt(fresh)).not.toBeNull();
  });

  it("sends nothing without a key, and reads nothing it has no key for", async () => {
    const enc = new FrameEncryptor();
    expect(await enc.encrypt(frame(100), "audio")).toBeNull();
    expect(await new FrameDecryptor().decrypt(frame(100))).toBeNull();
    expect(await new FrameDecryptor().decrypt(frame(10))).toBeNull();
  });

  it("a frame shorter than its header is sealed whole as readable bytes", async () => {
    const { enc, dec } = await pair();
    const tiny = frame(2);
    const sealed = (await enc.encrypt(tiny, "video-key")) as ArrayBuffer;
    expect(new Uint8Array((await dec.decrypt(sealed)) as ArrayBuffer)).toEqual(
      new Uint8Array(tiny),
    );
  });

  it("refuses a room key of the wrong size or a key id past a byte", async () => {
    await expect(senderKey(new Uint8Array(16), "p_ava", 1)).rejects.toThrow(
      RangeError,
    );
    await expect(senderKey(newRoomKey(), "p_ava", 256)).rejects.toThrow(
      RangeError,
    );
  });
});
