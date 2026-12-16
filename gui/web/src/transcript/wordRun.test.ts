import { describe, expect, it } from "vitest";
import { minimalProject } from "../test/fixtures";
import type { Selection, TranscriptWordView } from "../types/project";
import { wordRunOf } from "./wordRun";

function view(
  n: number,
  start: number,
  end: number,
  stored = n,
): TranscriptWordView {
  return {
    text: `w${n}`,
    start,
    end,
    word_index: n,
    timing_target: { track_id: "host", source_id: null, word_index: stored },
  } as TranscriptWordView;
}

function project(words: TranscriptWordView[]) {
  return minimalProject({
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          start: 0,
          end: 20,
          text: "",
          words,
        },
      ],
    },
  });
}

const range = (start: number, end: number): Selection => ({
  kind: "transcriptRange",
  trackId: "host",
  sourceId: null,
  startWordIndex: start,
  endWordIndex: end,
});

describe("wordRunOf", () => {
  it("reads consecutive words as one run: joined text, first start, last end", () => {
    const p = project([view(0, 0, 1), view(1, 1, 2), view(2, 2.5, 3)]);
    expect(wordRunOf(p, range(0, 2))).toEqual({
      target: {
        track_id: "host",
        source_id: null,
        word_index: 0,
        end_word_index: 2,
      },
      word: { text: "w0 w1 w2", start: 0, end: 3 },
    });
  });

  it("is null for one word, a gap in the stored words or a missing timing target", () => {
    expect(wordRunOf(project([view(0, 0, 1)]), range(0, 0))).toBeNull();
    expect(
      wordRunOf(project([view(0, 0, 1), view(1, 1, 2, 5)]), range(0, 1)),
    ).toBeNull();
    const bare = {
      ...view(1, 1, 2),
      timing_target: undefined,
    } as TranscriptWordView;
    expect(wordRunOf(project([view(0, 0, 1), bare]), range(0, 1))).toBeNull();
  });

  it("is null past ten seconds, where the waveform is too coarse", () => {
    expect(
      wordRunOf(project([view(0, 0, 1), view(1, 9, 10.5)]), range(0, 1)),
    ).toBeNull();
  });
});
