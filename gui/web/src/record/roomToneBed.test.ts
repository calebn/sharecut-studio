import { describe, expect, it } from "vitest";
import {
  MemorySink,
  roomToneDevicePath,
  roomToneWavPath,
} from "./keeper/store";
import { removeBed, restoreBedKey, saveBedKey } from "./roomToneBed";

const KEY = "ab".repeat(16);
const WAV = new Uint8Array([1, 2, 3, 4]);

async function restored(sink: MemorySink, wav = WAV): Promise<string | null> {
  let got: string | null = null;
  await restoreBedKey(sink, "s1", "p1", wav, (key) => {
    got = key;
  });
  return got;
}

describe("the bed's key beside its WAV", () => {
  it("restores the key saved with the same bytes", async () => {
    const sink = new MemorySink();
    await saveBedKey(sink, "s1", "p1", WAV, KEY);
    expect(await restored(sink)).toBe(KEY);
  });

  it("ignores a key saved with other bytes", async () => {
    const sink = new MemorySink();
    await saveBedKey(sink, "s1", "p1", WAV, KEY);
    expect(await restored(sink, new Uint8Array([9, 9]))).toBeNull();
  });

  it("ignores a missing, corrupt or malformed sidecar", async () => {
    const sink = new MemorySink();
    expect(await restored(sink)).toBeNull();
    const path = roomToneDevicePath("s1", "p1");
    for (const text of ["not json", "null", '{"key":1}', '{"sha256":"x"}']) {
      await sink.write(path, new TextEncoder().encode(text));
      expect(await restored(sink)).toBeNull();
    }
  });

  it("saves nothing for an unknown key", async () => {
    const sink = new MemorySink();
    await saveBedKey(sink, "s1", "p1", WAV, null);
    expect(await sink.read(roomToneDevicePath("s1", "p1"))).toBeNull();
  });

  it("is removed with the WAV", async () => {
    const sink = new MemorySink();
    await sink.write(roomToneWavPath("s1", "p1"), WAV);
    await saveBedKey(sink, "s1", "p1", WAV, KEY);
    await removeBed(sink, "s1", "p1");
    expect(await sink.read(roomToneWavPath("s1", "p1"))).toBeNull();
    expect(await sink.read(roomToneDevicePath("s1", "p1"))).toBeNull();
  });
});
