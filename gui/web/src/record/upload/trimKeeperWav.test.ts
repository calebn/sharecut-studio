import { describe, expect, it } from "vitest";
import { parseWavHeader, pcmWavHeader } from "../../audio/wavHeader";
import { recordedPieces, sliceKeeperWav } from "./trimKeeperWav";

function wavOf(ms: number): Uint8Array {
  const wav = new Uint8Array(44 + ms * 96);
  wav.set(pcmWavHeader(ms * 96, 48_000, 1));
  for (let at = 44; at < wav.length; at += 1) wav[at] = at % 251;
  return wav;
}

describe("sliceKeeperWav", () => {
  it("returns the same file when the stretch is all of it", () => {
    const wav = wavOf(1_000);
    expect(sliceKeeperWav(wav, 0, 1_000)).toBe(wav);
    expect(sliceKeeperWav(wav, 0, 9_000)).toBe(wav);
  });

  it.each([
    [0, 400],
    [300, 1_000],
  ])(
    "puts %i to %i ms under its own header and leaves the original alone",
    (startMs, endMs) => {
      const wav = wavOf(1_000);
      const before = wav.slice();
      const sliced = sliceKeeperWav(wav, startMs, endMs);
      const bytes = (endMs - startMs) * 96;
      expect(sliced.byteLength).toBe(44 + bytes);
      expect(parseWavHeader(sliced.slice().buffer).dataSize).toBe(bytes);
      expect(sliced.subarray(44)).toEqual(
        before.subarray(44 + startMs * 96, 44 + endMs * 96),
      );
      expect(wav).toEqual(before);
    },
  );
});

const pause = (at_ms: number, length_ms: number) => ({ at_ms, length_ms });

/**
 * The cases of the server's `test_on_record_spans`, as the status reply puts
 * them: only pauses that recording resumed from, and a limit that is the take's
 * end plus the server's half second. Landing trims what is left past the end.
 */
describe("recordedPieces", () => {
  it.each([
    [
      "a segment from after the pause",
      2_000,
      2_000,
      4_500,
      [pause(2_000, 3_000)],
      [[0, 2_000, 2_000]],
    ],
    ["a short overrun", 0, 2_500, 2_500, [], [[0, 2_500, 0]]],
    ["a long overrun", 0, 2_600, 2_500, [], [[0, 2_500, 0]]],
    ["a take still paused", 0, 9_000, 2_500, [], [[0, 2_500, 0]]],
    ["a pause that Stop closed", 0, 5_300, 2_500, [], [[0, 2_500, 0]]],
    [
      "two missed pauses",
      0,
      9_000,
      6_500,
      [pause(2_000, 1_000), pause(4_000, 2_000)],
      [
        [0, 2_000, 0],
        [3_000, 5_000, 2_000],
        [7_000, 9_000, 4_000],
      ],
    ],
    [
      "a limit inside the second stretch",
      0,
      60_000,
      5_000,
      [pause(2_000, 1_000)],
      [
        [0, 2_000, 0],
        [3_000, 6_000, 2_000],
      ],
    ],
    [
      "a heard pause, run over by a little",
      0,
      2_020,
      9_000,
      [pause(2_000, 3_000)],
      [[0, 2_000, 0]],
    ],
    ["a file that starts at the limit", 5_000, 1_000, 5_000, [], []],
  ])("splits %s", (_case, joinMs, durationMs, limitMs, pauses, expected) => {
    expect(
      recordedPieces(joinMs, durationMs, limitMs, pauses).map((piece) => [
        piece.startMs,
        piece.endMs,
        piece.joinOffsetMs,
      ]),
    ).toEqual(expected);
  });
});
