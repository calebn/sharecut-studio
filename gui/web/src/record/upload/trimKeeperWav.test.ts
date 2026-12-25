import { describe, expect, it } from "vitest";
import { parseWavHeader, pcmWavHeader } from "../../audio/wavHeader";
import { trimKeeperWav } from "./trimKeeperWav";

function wavOf(ms: number): Uint8Array {
  const wav = new Uint8Array(44 + ms * 96);
  wav.set(pcmWavHeader(ms * 96, 48_000, 1));
  for (let at = 44; at < wav.length; at += 1) wav[at] = at % 251;
  return wav;
}

describe("trimKeeperWav", () => {
  it("returns the same file when it ends at or before the limit", () => {
    const wav = wavOf(1_000);
    expect(trimKeeperWav(wav, 2_000, 3_000)).toBe(wav);
    expect(trimKeeperWav(wav, 0, 9_000)).toBe(wav);
  });

  it("cuts a file that crosses the limit and leaves the original alone", () => {
    const wav = wavOf(1_000);
    const before = wav.slice();
    const trimmed = trimKeeperWav(wav, 2_000, 2_400);
    expect(trimmed?.byteLength).toBe(44 + 400 * 96);
    expect(parseWavHeader(trimmed?.slice().buffer ?? wav.buffer).dataSize).toBe(
      400 * 96,
    );
    expect(trimmed?.subarray(44)).toEqual(before.subarray(44, 44 + 400 * 96));
    expect(wav).toEqual(before);
  });

  it("returns null for a file that starts at or past the limit", () => {
    expect(trimKeeperWav(wavOf(10), 3_000, 3_000)).toBeNull();
    expect(trimKeeperWav(wavOf(10), 4_000, 3_000)).toBeNull();
  });
});
