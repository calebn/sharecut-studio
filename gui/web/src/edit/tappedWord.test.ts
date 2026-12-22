import { describe, expect, it } from "vitest";
import { minimalProject } from "../test/fixtures";
import {
  scriptUtterance,
  scriptUtterances,
  scriptWord,
} from "../test/scriptHostKit";
import type { TappedWord } from "../utils/rangeSelect";
import { tappedWordOf } from "./tappedWord";

const project = minimalProject({
  transcript: { utterances: scriptUtterances() },
});
const back: TappedWord = {
  trackId: "host",
  sourceId: null,
  wordIndex: 1,
  start: 10.5,
};
const of = (tappedWord: TappedWord | null, over = {}) =>
  tappedWordOf({ selection: null, project, tappedWord, ...over });

describe("tappedWordOf", () => {
  it("names the tapped word while its index still has its start", () => {
    expect(of(back)).toEqual({
      trackId: "host",
      sourceId: null,
      wordIndex: 1,
    });
  });

  it("is null without a tap or a project", () => {
    expect(of(null)).toBeNull();
    expect(of(back, { project: null })).toBeNull();
  });

  it("is null while anything is selected", () => {
    expect(
      of(back, { selection: { kind: "track", trackId: "host" } }),
    ).toBeNull();
  });

  it("is null when the start moved", () => {
    expect(of({ ...back, start: 10.6 })).toBeNull();
  });

  it("is null when the words were renumbered", () => {
    expect(of({ ...back, wordIndex: 2 })).toBeNull();
  });

  it("is null when the word is gone", () => {
    expect(of({ ...back, wordIndex: 99 })).toBeNull();
  });

  it("is null once the word has been cut", () => {
    const utterances = scriptUtterances();
    const word = utterances
      .flatMap((u) => u.words ?? [])
      .find((w) => w.start === back.start)!;
    word.mappable = false;
    const cut = minimalProject({ transcript: { utterances } });
    expect(of(back, { project: cut })).toBeNull();
  });

  it("reads the lane it was tapped on when two share an index", () => {
    const two = minimalProject({
      transcript: {
        utterances: [
          scriptUtterance("host", "Maya", [scriptWord("yes", 0, 1)]),
          scriptUtterance("guest", "Anneke", [scriptWord("no", 0, 2)]),
        ],
      },
    });
    expect(
      of(
        { trackId: "guest", sourceId: null, wordIndex: 0, start: 2 },
        { project: two },
      ),
    ).toEqual({ trackId: "guest", sourceId: null, wordIndex: 0 });
  });
});
