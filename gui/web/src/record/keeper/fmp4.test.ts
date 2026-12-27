import { describe, expect, it } from "vitest";
import {
  fmp4Fragment,
  fmp4Init,
  fmp4SoundFragment,
} from "../../test/fmp4Boxes";
import { concatBytes, createFmp4Splitter } from "./fmp4";

describe("createFmp4Splitter with sound beside the picture", () => {
  const init = fmp4Init({ sound: true });

  it("times fragments by the picture", () => {
    const parts = [0, 2].map((at) =>
      fmp4Fragment({ startSec: at, durationSec: 2, soundStartSec: at + 0.4 }),
    );
    const found = createFmp4Splitter()(concatBytes(init, ...parts));
    expect(found.map((f) => [f.startSec, f.durationSec])).toEqual([
      [0, 2],
      [2, 2],
    ]);
    expect(found.map((f) => f.data)).toEqual(parts);
    expect(found[0]?.init).toEqual(init);
  });

  it.each(["absent", "empty"] as const)(
    "keeps sound alone with the next picture (its track %s)",
    (track) => {
      const early = fmp4SoundFragment(0, track);
      const between = fmp4SoundFragment(2, track);
      const [first, second] = [0, 2].map((at) =>
        fmp4Fragment({ startSec: at, durationSec: 2 }),
      ) as [Uint8Array, Uint8Array];
      const split = createFmp4Splitter();
      expect(split(concatBytes(init, early))).toEqual([]);
      const found = [
        ...split(first),
        ...split(between.slice(0, 20)),
        ...split(concatBytes(between.slice(20), second)),
        // Nothing follows this one: a file may end before it.
        ...split(fmp4SoundFragment(4, track)),
      ];
      expect(found.map((f) => f.data)).toEqual([
        concatBytes(early, first),
        concatBytes(between, second),
      ]);
      expect(found.map((f) => f.startSec)).toEqual([0, 2]);
    },
  );
});
