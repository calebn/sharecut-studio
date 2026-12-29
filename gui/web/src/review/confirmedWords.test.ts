import { describe, expect, it } from "vitest";
import { confirmWord } from "./confirmedWords";
import { wordIdOf } from "./reviewItems";

describe("confirmWord", () => {
  const at = (n: number, track = "host") => wordIdOf(track, null, n);

  it("drops the later words of that transcript when one becomes several", () => {
    const ids = new Set([at(2), at(12), at(12, "guest")]);
    confirmWord(ids, at(5), "a");
    expect(ids.size).toBe(4);
    confirmWord(ids, at(5), "a lot");
    expect([...ids]).toEqual([at(2), at(12, "guest"), at(5)]);
  });
});
