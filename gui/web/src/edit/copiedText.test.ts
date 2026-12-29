import { describe, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { scriptUtterance, scriptWord } from "../test/scriptHostKit";
import type { TranscriptWordView } from "../types/project";
import { copiedText } from "./copiedText";

const copied = (words: TranscriptWordView[]) =>
  copiedText(
    minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      transcript: { utterances: [scriptUtterance("host", "Maya", words)] },
    }),
    {
      kind: "transcriptRange",
      trackId: "host",
      startWordIndex: 0,
      endWordIndex: words.length - 1,
    },
  );

describe("copiedText", () => {
  it("copies Chinese words without spaces, also where a word was cut", () => {
    expect(
      copied([
        scriptWord("我", 0, 1),
        scriptWord("嗯", 1, 2, { mappable: false }),
        scriptWord("们", 2, 3),
        scriptWord("用", 3, 4),
        scriptWord("iPhone。", 4, 5),
      ]),
    ).toBe("我们用 iPhone。");
  });

  it("copies English words with a space each", () => {
    expect(copied([scriptWord("So,", 0, 1), scriptWord("you", 1, 2)])).toBe(
      "So, you",
    );
  });
});
