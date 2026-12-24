import { describe, expect, it } from "vitest";
import { newRoomKey } from "./frameCrypto";
import {
  type EncodedFrameLike,
  LiveKeyring,
  MAX_ROOM_KEYS,
} from "./liveKeyring";
import { MIN_ROTATE_MS, OLD_KEY_GRACE_MS, SWITCH_DELAY_MS } from "./roomKeys";

const bytes = (n: number, seed = 3): ArrayBuffer =>
  Uint8Array.from({ length: n }, (_, i) => (i * 13 + seed) % 256).buffer;

function frame(
  mimeType: string | undefined,
  type?: string,
  n = 300,
): EncodedFrameLike & { original: Uint8Array } {
  const data = bytes(n);
  return {
    data,
    type,
    getMetadata: () => ({ mimeType }),
    original: new Uint8Array(data.slice(0)),
  };
}

const VP8 = "video/VP8";
const OPUS = "audio/opus";

async function room(epoch = 1) {
  const roomKey = newRoomKey();
  const ava = new LiveKeyring("p_ava");
  const bea = new LiveKeyring("p_bea");
  await ava.addRoomKey(epoch, roomKey);
  await bea.addRoomKey(epoch, roomKey);
  ava.setSendEpoch(epoch);
  bea.setSendEpoch(epoch);
  return { ava, bea, roomKey };
}

describe("the live keyring (#6557)", () => {
  it("one person's sealed frame opens for another, as it was encoded", async () => {
    const { ava, bea } = await room();
    for (const [media, f] of [
      ["video", frame(VP8, "key")],
      ["video", frame(VP8, "delta")],
      ["audio", frame(OPUS)],
    ] as const) {
      expect(await ava.seal(f, media)).toBe(true);
      expect(new Uint8Array(f.data)).not.toEqual(f.original);
      expect(await bea.open(f, "p_ava", media)).toBe(true);
      expect(new Uint8Array(f.data)).toEqual(f.original);
    }
  });

  it("drops what it can't seal: no key to send under, another codec, an empty frame", async () => {
    const solo = new LiveKeyring("p_ava");
    expect(await solo.seal(frame(VP8, "key"), "video")).toBe(false);
    const { ava } = await room();
    expect(await ava.seal(frame("video/H264", "key"), "video")).toBe(false);
    expect(await ava.seal(frame("audio/red"), "audio")).toBe(false);
    expect(await ava.seal(frame(OPUS), "video")).toBe(false); // not this track's codec
    expect(await ava.seal(frame(VP8, "empty"), "video")).toBe(false);
    expect(await ava.seal(frame(undefined, "key"), "video")).toBe(false);
  });

  it("a frame without a MIME type is sealed only when the codec was pinned", async () => {
    const { ava, bea } = await room();
    const f = frame(undefined, "key");
    expect(await ava.seal(f, "video", "video/vp8")).toBe(true);
    expect(await bea.open(f, "p_ava", "video")).toBe(true);
  });

  it("never opens its own frames, nor another track's", async () => {
    const { ava, bea } = await room();
    const f = frame(OPUS);
    await ava.seal(f, "audio");
    const copy = { ...f, data: f.data.slice(0) };
    expect(await ava.open(f, "p_ava", "audio")).toBe(false);
    expect(await bea.open(copy, "p_ava", "video")).toBe(false);
  });

  it("a rotation: everyone reads the new key before anyone sends under it", async () => {
    const { ava, bea } = await room(1);
    const before = frame(OPUS);
    await ava.seal(before, "audio");
    const next = newRoomKey();
    await bea.addRoomKey(2, next);
    await ava.addRoomKey(2, next);
    const still = frame(OPUS);
    await ava.seal(still, "audio");
    expect(ava.epoch).toBe(1);
    ava.setSendEpoch(2);
    const after = frame(OPUS);
    await ava.seal(after, "audio");
    expect(new Uint8Array(after.data).at(-1)).toBe(2);
    for (const f of [before, still, after]) {
      expect(await bea.open(f, "p_ava", "audio")).toBe(true);
    }
    // Once the old key is dropped, its frames no longer open.
    const late = frame(OPUS);
    ava.setSendEpoch(1);
    await ava.seal(late, "audio");
    bea.dropEpoch(1);
    expect(await bea.open(late, "p_ava", "audio")).toBe(false);
  });

  it("a mute sends nothing and the unmute keeps the same IV space", async () => {
    const { ava, bea } = await room();
    const one = frame(OPUS);
    await ava.seal(one, "audio");
    ava.setSending(false);
    expect(await ava.seal(frame(OPUS), "audio")).toBe(false);
    ava.setSending(true);
    const two = frame(OPUS);
    await ava.seal(two, "audio");
    const salt = (f: EncodedFrameLike) =>
      new Uint8Array(f.data).subarray(-14, -6).join(",");
    expect(salt(two)).toBe(salt(one));
    expect(await bea.open(two, "p_ava", "audio")).toBe(true);
  });

  it("the first frame from someone new opens: it waits for their key", async () => {
    const { ava, bea } = await room();
    const first = frame(VP8, "key");
    await ava.seal(first, "video");
    expect(await bea.open(first, "p_ava", "video")).toBe(true);
    expect(new Uint8Array(first.data)).toEqual(first.original);
  });

  it("dropping the epoch it sends under stops sending", async () => {
    const { ava } = await room();
    ava.dropEpoch(1);
    expect(ava.epoch).toBeNull();
    expect(await ava.seal(frame(OPUS), "audio")).toBe(false);
  });

  it("keeps a few room keys, never the one it sends under", async () => {
    const ring = new LiveKeyring("p_bea");
    const keys = [newRoomKey(), newRoomKey(), newRoomKey()];
    await ring.addRoomKey(1, keys[0] as Uint8Array);
    ring.setSendEpoch(1);
    await ring.addRoomKey(2, keys[1] as Uint8Array);
    // Someone sending under epoch 2, met before it is pushed out.
    const ava = new LiveKeyring("p_ava");
    await ava.addRoomKey(2, keys[1] as Uint8Array);
    ava.setSendEpoch(2);
    const early = frame(OPUS);
    await ava.seal(early, "audio");
    expect(await ring.open(early, "p_ava", "audio")).toBe(true);
    for (let epoch = 3; epoch <= MAX_ROOM_KEYS + 2; epoch += 1) {
      await ring.addRoomKey(epoch, newRoomKey());
    }
    expect(ring.epoch).toBe(1);
    expect(await ring.seal(frame(OPUS), "audio")).toBe(true);
    // Epoch 2 was the oldest it didn't send under, so it went.
    const late = frame(OPUS);
    await ava.seal(late, "audio");
    expect(await ring.open(late, "p_ava", "audio")).toBe(false);
  });

  it("refuses a send epoch it has no key for, or a bad room key", async () => {
    const ring = new LiveKeyring("p_ava");
    expect(() => ring.setSendEpoch(3)).toThrow(RangeError);
    await expect(ring.addRoomKey(1, new Uint8Array(8))).rejects.toThrow(
      RangeError,
    );
  });

  it("clearing forgets every key", async () => {
    const { ava, bea } = await room();
    const f = frame(OPUS);
    await ava.seal(f, "audio");
    bea.clear();
    expect(await bea.open(f, "p_ava", "audio")).toBe(false);
    ava.clear();
    expect(await ava.seal(frame(OPUS), "audio")).toBe(false);
  });

  it("keeps every key that can still be in use during rotations", () => {
    const inUse = Math.ceil(
      (SWITCH_DELAY_MS + OLD_KEY_GRACE_MS) / MIN_ROTATE_MS,
    );
    expect(MAX_ROOM_KEYS).toBeGreaterThan(inUse);
  });
});
